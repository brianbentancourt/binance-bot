"""Suite de verificación del bot.

Corre sin pytest:      python tests/test_bot.py
O con pytest si lo tenés instalado:   pytest tests/

Usa un cliente de Binance simulado: no toca la red ni ninguna cuenta real.
"""
import json
import os
import sys
import tempfile
import time

import numpy as np
from binance.exceptions import BinanceAPIException

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import config as config_mod          # noqa: E402
import logger as logger_mod          # noqa: E402
from strategy import MovingAverageCrossover, rolling_mean   # noqa: E402
from metrics import Trade, compute_metrics                  # noqa: E402
from risk import (RiskManager, position_notional, floor_step,             # noqa: E402
                  FIXED_FRACTION, RISK_BASED)
from backtest import Candles, run_backtest                   # noqa: E402


# ------------------------------------------------------------------ utilidades

SYMBOL_INFO = {
    'symbol': 'BTCUSDT', 'baseAsset': 'BTC', 'quoteAsset': 'USDT',
    'orderTypes': ['LIMIT', 'MARKET', 'STOP_LOSS_LIMIT'],
    'filters': [
        {'filterType': 'LOT_SIZE', 'stepSize': '0.00001000', 'minQty': '0.00001000'},
        {'filterType': 'PRICE_FILTER', 'tickSize': '0.01000000'},
        {'filterType': 'NOTIONAL', 'minNotional': '5.00000000'},
    ],
}

CFG = {
    "api_key": "k", "api_secret": "s", "testnet_api_key": "", "testnet_api_secret": "",
    "symbol": "BTCUSDT", "interval": "1h", "usdt_amount": 1000.0, "risk": 0.1,
    "trailing_stop": 0.02, "testnet": True, "ma_fast": 3, "ma_slow": 5,
    "sizing_mode": FIXED_FRACTION, "max_position_pct": 0.25, "take_profit": 0.0,
    "exit_on_cross": False, "stop_on_exchange": False, "stop_limit_offset": 0.002,
    "max_daily_loss_pct": 0.0, "max_daily_trades": 0, "max_consecutive_losses": 0,
    "max_drawdown_pct": 0.0, "poll_seconds": 60,
}


def klines_desde(closes, highs=None, lows=None):
    """La última entrada representa la vela EN CURSO (sin cerrar)."""
    highs = highs or closes
    lows = lows or closes
    return [[1_700_000_000_000 + i * 3_600_000, str(c), str(highs[i]), str(lows[i]),
             str(c), "1", 1_700_000_000_000 + (i + 1) * 3_600_000 - 1,
             "0", 0, "0", "0", "0"]
            for i, c in enumerate(closes)]


class FakeClient:
    """Cliente de Binance simulado."""

    def __init__(self, closes, price, balances, buy=None, sell=None, my_trades=None,
                 open_orders=None, orders=None):
        self.closes = closes
        self.price = price
        self.balances = balances
        self.buy_resp = buy
        self.sell_resp = sell
        self.my_trades = my_trades or []
        self.open_orders = open_orders or []
        self.orders = orders or {}
        self.llamadas = []
        self.timestamp_offset = 0

    def ping(self):
        return {}

    def get_server_time(self):
        return {'serverTime': 1_700_000_000_000}

    def get_symbol_info(self, symbol):
        return json.loads(json.dumps(SYMBOL_INFO))

    def get_klines(self, symbol, interval, limit=None, **kw):
        return klines_desde(self.closes)

    def get_symbol_ticker(self, symbol):
        return {'price': str(self.price)}

    def get_asset_balance(self, asset):
        saldo = self.balances.get(asset, 0.0)
        if isinstance(saldo, tuple):
            return {'free': str(saldo[0]), 'locked': str(saldo[1])}
        return {'free': str(saldo), 'locked': '0.0'}

    def get_my_trades(self, symbol, **kw):
        return self.my_trades

    def get_open_orders(self, symbol):
        return list(self.open_orders)

    def get_order(self, symbol, orderId):
        return self.orders[orderId]

    def cancel_order(self, symbol, orderId):
        self.llamadas.append(('CANCEL', orderId))
        self.open_orders = [o for o in self.open_orders if o['orderId'] != orderId]
        return {'orderId': orderId, 'status': 'CANCELED'}

    def create_order(self, **params):
        self.llamadas.append(('CREATE', params))
        orden = {'orderId': 9001, 'status': 'NEW', **params}
        self.open_orders.append(orden)
        self.orders[9001] = orden
        return orden

    def order_market_buy(self, symbol, quantity):
        self.llamadas.append(('BUY', quantity))
        return self.buy_resp

    def order_market_sell(self, symbol, quantity):
        self.llamadas.append(('SELL', quantity))
        return self.sell_resp


def nuevo_bot(cliente, estado=None, cfg=None):
    """Bot con setup() ya resuelto contra el cliente falso."""
    from main import Bot
    for f in ("state.json", "trades.csv"):
        if os.path.exists(f):
            os.remove(f)
    if estado is not None:
        with open("state.json", "w") as fh:
            json.dump(estado, fh)

    b = Bot()
    b.logs = []
    b._log = lambda m: b.logs.append(str(m))
    b.cfg = dict(CFG)
    if cfg:
        b.cfg.update(cfg)
    b.client = cliente
    info = cliente.get_symbol_info("BTCUSDT")
    info.update(step_size=0.00001, qty_precision=5, tick_size=0.01,
                price_precision=2, min_notional=5.0, tipo_stop='STOP_LOSS_LIMIT')
    b.symbol_info = info
    b.stop_en_exchange = bool(b.cfg.get('stop_on_exchange'))
    b.strat = MovingAverageCrossover(b.cfg['ma_fast'], b.cfg['ma_slow'])
    b.riesgo = RiskManager(b.cfg)
    b._load_state()
    return b


# --------------------------------------------------------------------- estrategia

def test_signals_coincide_con_la_formula_original():
    closes = list(np.random.RandomState(0).normal(100, 5, 300).cumsum() / 10 + 100)
    s = MovingAverageCrossover(10, 50)
    compras, ventas = s.signals(closes)
    for i in range(51, len(closes)):
        sub = closes[:i + 1]
        f_act = np.mean(sub[-10:])
        l_act = np.mean(sub[-50:])
        f_ant = np.mean(sub[-11:-1])
        l_ant = np.mean(sub[-51:-1])
        esperado_compra = bool(f_act > l_act and f_ant <= l_ant)
        esperado_venta = bool(f_act < l_act and f_ant >= l_ant)
        assert bool(compras[i]) == esperado_compra, f"compra difiere en i={i}"
        assert bool(ventas[i]) == esperado_venta, f"venta difiere en i={i}"


def test_should_buy_usa_la_ultima_vela():
    s = MovingAverageCrossover(3, 5)
    closes = [100.0] * 8 + [200.0]
    compras, _ = s.signals(closes)
    assert bool(compras[-1]) is True
    assert s.should_buy(closes) is True
    assert isinstance(s.should_buy(closes), bool), "debe devolver bool de Python, no np.bool_"


def test_sin_historia_suficiente_no_hay_senal():
    s = MovingAverageCrossover(3, 5)
    assert s.should_buy([100.0, 101.0]) is False
    assert s.should_sell([100.0, 101.0]) is False


def test_medias_invalidas_fallan_temprano():
    for rapida, lenta in ((50, 10), (10, 10), (0, 10), (-1, 5)):
        try:
            MovingAverageCrossover(rapida, lenta)
        except ValueError:
            continue
        raise AssertionError(f"MA({rapida},{lenta}) debería fallar")


def test_rolling_mean():
    assert np.isnan(rolling_mean([1, 2], 3)).all()
    r = rolling_mean([1.0, 2.0, 3.0, 4.0], 2)
    assert np.isnan(r[0])
    assert abs(r[1] - 1.5) < 1e-12 and abs(r[3] - 3.5) < 1e-12


# ------------------------------------------------------------------------ metrics

def _trade(pnl, cost=100.0, fees=0.2):
    return Trade(entry_price=100.0, exit_price=100.0 + pnl, qty=1.0,
                 cost=cost, revenue=cost + pnl, fees=fees)


def test_metricas_basicas():
    m = compute_metrics([_trade(10), _trade(-5), _trade(20), _trade(-5)], 1000.0)
    assert m["n_trades"] == 4 and m["n_wins"] == 2 and m["n_losses"] == 2
    assert abs(m["win_rate"] - 0.5) < 1e-12
    assert abs(m["total_pnl"] - 20.0) < 1e-9
    assert abs(m["gross_profit"] - 30.0) < 1e-9
    assert abs(m["gross_loss"] - 10.0) < 1e-9
    assert abs(m["profit_factor"] - 3.0) < 1e-9
    assert abs(m["expectancy"] - 5.0) < 1e-9
    assert abs(m["total_fees"] - 0.8) < 1e-9
    assert abs(m["total_pnl_sin_comisiones"] - 20.8) < 1e-9


def test_drawdown_maximo():
    # +100, -50, -30, +10  ->  pico 1100, fondo 1020  ->  DD = 80
    m = compute_metrics([_trade(100), _trade(-50), _trade(-30), _trade(10)], 1000.0)
    assert abs(m["max_drawdown"] - 80.0) < 1e-9
    assert abs(m["max_drawdown_pct"] - 80.0 / 1100.0) < 1e-9
    assert m["max_consecutive_losses"] == 2
    assert abs(m["final_equity"] - 1030.0) < 1e-9


def test_metricas_sin_operaciones():
    m = compute_metrics([], 1000.0)
    assert m["n_trades"] == 0 and m["total_pnl"] == 0.0


# --------------------------------------------------------------------------- risk

def test_dimensionado_fraccion_fija():
    # comportamiento histórico: la posición es capital * risk
    assert abs(position_notional(FIXED_FRACTION, 1000, 0.01, 0.02, 0.25) - 10.0) < 1e-9


def test_dimensionado_por_riesgo_y_su_tope():
    # arriesgar 1% de 1000 con stop de 2% => posición de 500
    assert abs(position_notional(RISK_BASED, 1000, 0.01, 0.02, 1.0) - 500.0) < 1e-9
    # con tope del 25% queda en 250
    assert abs(position_notional(RISK_BASED, 1000, 0.01, 0.02, 0.25) - 250.0) < 1e-9
    # sin stop no se puede dimensionar por riesgo
    assert position_notional(RISK_BASED, 1000, 0.01, 0.0, 0.25) == 0.0


def test_floor_step_no_redondea_hacia_arriba():
    assert abs(floor_step(0.999, 0.00001) - 0.999) < 1e-12
    assert abs(floor_step(0.9999999, 0.001) - 0.999) < 1e-12
    assert floor_step(0.0000001, 0.00001) == 0.0


def test_freno_por_perdida_diaria_se_levanta_al_dia_siguiente():
    g = RiskManager({"usdt_amount": 1000.0, "max_daily_loss_pct": 0.05})
    st = {"day": "2026-01-01", "day_pnl": 0.0, "day_trades": 0, "realized_pnl": 0.0,
          "consecutive_losses": 0, "peak_equity": 1000.0, "halted": False, "halt_reason": ""}
    assert g.register_trade(st, -60.0, "2026-01-01") != ""
    assert st["halted"] is True
    assert g.can_open(st)[0] is False
    g.rollover(st, "2026-01-02")
    assert st["halted"] is False and st["day_pnl"] == 0.0
    assert g.can_open(st)[0] is True


def test_freno_por_racha_es_permanente():
    g = RiskManager({"usdt_amount": 1000.0, "max_consecutive_losses": 3})
    st = {"day": "2026-01-01", "day_pnl": 0.0, "day_trades": 0, "realized_pnl": 0.0,
          "consecutive_losses": 0, "peak_equity": 1000.0, "halted": False, "halt_reason": ""}
    for _ in range(3):
        g.register_trade(st, -5.0, "2026-01-01")
    assert st["halted"] is True and "racha" in st["halt_reason"]
    g.rollover(st, "2026-01-02")
    assert st["halted"] is True, "un freno por racha no debe levantarse solo"


def test_freno_por_drawdown():
    g = RiskManager({"usdt_amount": 1000.0, "max_drawdown_pct": 0.20})
    st = {"day": "2026-01-01", "day_pnl": 0.0, "day_trades": 0, "realized_pnl": 0.0,
          "consecutive_losses": 0, "peak_equity": 1000.0, "halted": False, "halt_reason": ""}
    g.register_trade(st, 200.0, "2026-01-01")     # pico 1200
    assert st["halted"] is False
    g.register_trade(st, -250.0, "2026-01-02")    # 950 => -20.8%
    assert st["halted"] is True and "drawdown" in st["halt_reason"]


def test_limite_de_operaciones_diarias():
    g = RiskManager({"usdt_amount": 1000.0, "max_daily_trades": 2})
    st = {"day": "2026-01-01", "day_pnl": 0.0, "day_trades": 0, "realized_pnl": 0.0,
          "consecutive_losses": 0, "peak_equity": 1000.0, "halted": False, "halt_reason": ""}
    g.register_trade(st, 1.0, "2026-01-01")
    assert g.can_open(st)[0] is True
    g.register_trade(st, 1.0, "2026-01-01")
    assert g.can_open(st)[0] is False


# ------------------------------------------------------------------------- config

def test_validacion_detecta_medias_invertidas():
    cfg = dict(CFG, ma_fast=50, ma_slow=10)
    assert any("rápida" in p for p in config_mod.validate_config(cfg))


def test_validacion_detecta_rangos_invalidos():
    assert any("risk" in p for p in config_mod.validate_config(dict(CFG, risk=1.5)))
    assert any("trailing_stop" in p for p in config_mod.validate_config(dict(CFG, trailing_stop=0)))
    assert any("sizing_mode" in p for p in config_mod.validate_config(dict(CFG, sizing_mode="x")))


def test_config_valida_no_da_problemas():
    assert config_mod.validate_config(dict(CFG)) == []


def test_testnet_y_real_no_comparten_archivo_de_operaciones():
    """Mezclar un PnL de juguete con el real haría mentir al análisis."""
    cfg = dict(CFG, trades_file="trades.csv", trades_file_testnet="trades_testnet.csv")
    real = config_mod.trades_file(dict(cfg, testnet=False))
    test = config_mod.trades_file(dict(cfg, testnet=True))
    assert real == "trades.csv"
    assert test == "trades_testnet.csv"
    assert real != test


def test_telegram_se_puede_configurar_por_entorno():
    """El token es un secreto: debe poder vivir en el .env y no en config.json."""
    variables = ("NOTIFY_TELEGRAM_TOKEN", "NOTIFY_TELEGRAM_CHAT_ID")
    guardadas = {v: os.environ.get(v) for v in variables}
    try:
        os.environ["NOTIFY_TELEGRAM_TOKEN"] = "123:token-de-prueba"
        os.environ["NOTIFY_TELEGRAM_CHAT_ID"] = "8457487479"
        cfg = config_mod.apply_env_overrides(config_mod.get_default_config())
        assert cfg["notify_telegram_token"] == "123:token-de-prueba"
        assert cfg["notify_telegram_chat_id"] == "8457487479"

        from notifier import Notifier
        n = Notifier(cfg, log=lambda m: None)
        assert n.configurado is True
    finally:
        for v, valor in guardadas.items():
            os.environ.pop(v, None)
            if valor is not None:
                os.environ[v] = valor


def test_el_token_de_telegram_no_se_guarda_en_config_json():
    """Un secreto que viene del entorno no debe terminar escrito en disco."""
    assert "notify_telegram_token" in config_mod.SECRET_KEYS
    variables = ("NOTIFY_TELEGRAM_TOKEN",)
    guardadas = {v: os.environ.get(v) for v in variables}
    previo = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            os.chdir(d)
            os.environ["NOTIFY_TELEGRAM_TOKEN"] = "secreto-que-no-debe-persistir"
            config_mod.load_config()          # crea config.json y aplica el entorno
            en_disco = json.load(open(config_mod.CONFIG_FILE, encoding="utf-8-sig"))
            assert en_disco["notify_telegram_token"] == "", en_disco["notify_telegram_token"]
        finally:
            os.chdir(previo)
            for v, valor in guardadas.items():
                os.environ.pop(v, None)
                if valor is not None:
                    os.environ[v] = valor


def test_config_con_bom_no_se_descarta_en_silencio():
    """El Bloc de notas de Windows guarda con BOM y json.load lo rechaza.
    Sin tolerarlo, la configuración del usuario se ignora sin avisar."""
    import io as _io
    previo = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            os.chdir(d)
            cfg = config_mod.get_default_config()
            cfg["symbol"] = "ETHUSDT"
            cfg["ma_fast"] = 7
            _io.open(config_mod.CONFIG_FILE, "w", encoding="utf-8-sig").write(
                json.dumps(cfg, indent=4))
            leido = config_mod.load_config(aplicar_entorno=False)
            assert leido["symbol"] == "ETHUSDT", leido["symbol"]
            assert leido["ma_fast"] == 7
        finally:
            os.chdir(previo)


def test_env_se_carga_sin_que_el_llamador_haga_nada():
    """Antes load_dotenv() vivía en Bot.setup(), así que cualquier script que
    llamara a load_config() por su cuenta no veía las credenciales del .env."""
    guardadas = {v: os.environ.get(v) for v in config_mod.ENV_OVERRIDES.values()}
    for v in guardadas:
        os.environ.pop(v, None)
    previo = os.getcwd()
    try:
        with tempfile.TemporaryDirectory() as d:
            # En Windows no se puede borrar el directorio que sigue siendo el
            # de trabajo: hay que volver antes de salir del contexto.
            try:
                os.chdir(d)
                with open(config_mod.ENV_FILE, "w", encoding="utf-8") as f:
                    f.write("TESTNET_API_KEY=clave-de-prueba\n")
                    f.write("TESTNET_SECRET_KEY=secreto-de-prueba\n")
                cfg = config_mod.apply_env_overrides(config_mod.get_default_config())
                assert cfg["testnet_api_key"] == "clave-de-prueba", cfg["testnet_api_key"]
                assert cfg["testnet_api_secret"] == "secreto-de-prueba"
                assert config_mod.active_keys(cfg) == ("clave-de-prueba",
                                                       "secreto-de-prueba")
                assert config_mod.validate_config(cfg) == []
            finally:
                os.chdir(previo)
    finally:
        for v, valor in guardadas.items():
            os.environ.pop(v, None)
            if valor is not None:
                os.environ[v] = valor


def test_el_env_se_busca_en_el_directorio_de_trabajo():
    """Dentro de un .exe, buscarlo junto a config.py apuntaría a la carpeta
    temporal de PyInstaller y el .env del usuario nunca se encontraría."""
    import inspect
    fuente = inspect.getsource(config_mod._cargar_dotenv)
    assert "os.getcwd()" in fuente, "el .env debe buscarse en el directorio de trabajo"


def test_el_log_se_escribe_a_disco():
    """Una corrida de semanas no puede vivir sólo en la consola: la ventana se
    cierra y no queda forma de revisar qué pasó de madrugada."""
    import main as main_mod
    previo = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            os.chdir(d)
            b = main_mod.Bot()
            b._log("linea de prueba con acentos: ñ á")
            assert os.path.exists(main_mod.LOG_FILE)
            contenido = open(main_mod.LOG_FILE, encoding="utf-8").read()
            assert "linea de prueba con acentos: ñ á" in contenido
            assert contenido[:4].isdigit(), "cada linea debe llevar marca de tiempo"
        finally:
            os.chdir(previo)


def test_el_log_no_puede_tumbar_al_bot():
    """Si el disco está lleno o el archivo bloqueado, el bot tiene que seguir."""
    import main as main_mod
    previo = main_mod.LOG_FILE
    try:
        # una ruta imposible: la escritura falla siempre
        main_mod.LOG_FILE = os.path.join("no", "existe", "ni", "va", "a", "existir.log")
        b = main_mod.Bot()
        b.log_queue = None
        b._log("esto no debe propagar ninguna excepción")
    finally:
        main_mod.LOG_FILE = previo


def test_stop_activa_el_evento_aunque_el_hilo_sea_ajeno():
    """Si el bucle corre en un hilo que no creó start(), stop() igual tiene que
    frenarlo. Antes el set() estaba dentro del `if` y el bot no paraba nunca."""
    from main import Bot
    b = Bot()
    b._log = lambda m: None
    assert b.bot_thread is None
    assert not b.stop_event.is_set()
    b.stop()
    assert b.stop_event.is_set(), "stop() debe activar el evento siempre"


def test_precio_y_cantidad_tambien_van_sin_ruido_de_float():
    with tempfile.TemporaryDirectory() as d:
        ruta = os.path.join(d, "t.csv")
        previo = logger_mod._ruta_activa
        try:
            logger_mod.set_log_file(ruta)
            # 14.63722379.../0.00019 da 77038.01999999999 en coma flotante
            logger_mod.log_trade("BUY", "BTCUSDT", 77038.01999999999, 0.00019,
                                 cost=14.637223799999999)
        finally:
            logger_mod.set_log_file(previo)
        fila = logger_mod.read_trades(ruta)[0]
        assert fila["price"] == "77038.0200000000", fila["price"]
        assert fila["quantity"] == "0.0001900000", fila["quantity"]


def test_log_file_respeta_el_override():
    previo = logger_mod._ruta_activa
    try:
        logger_mod.set_log_file("otro.csv")
        assert logger_mod.log_file() == "otro.csv"
        logger_mod.set_log_file(None)
        assert logger_mod.log_file() == "trades.csv"
    finally:
        logger_mod.set_log_file(previo)


def test_active_keys_separa_real_de_testnet():
    cfg = dict(CFG, api_key="REAL", api_secret="REALS",
               testnet_api_key="TEST", testnet_api_secret="TESTS")
    assert config_mod.active_keys(dict(cfg, testnet=True)) == ("TEST", "TESTS")
    assert config_mod.active_keys(dict(cfg, testnet=False)) == ("REAL", "REALS")
    # compatibilidad: sin claves de testnet, usa las genéricas
    viejo = dict(CFG, api_key="A", api_secret="B", testnet_api_key="", testnet_api_secret="")
    assert config_mod.active_keys(dict(viejo, testnet=True)) == ("A", "B")


# ------------------------------------------------------------------------- logger

def test_pnl_cero_no_se_escribe_vacio():
    with tempfile.TemporaryDirectory() as d:
        ruta = os.path.join(d, "t.csv")
        # LOG_FILE se fija ANTES de la primera escritura: si no, log_trade
        # escribiría en el trades.csv real del proyecto.
        os.environ["LOG_FILE"] = ruta
        try:
            logger_mod.log_trade("SELL", "BTCUSDT", 100.0, 1.0, revenue=100.0, pnl=0.0,
                                 fee=0.0, fee_asset="USDT", reason="test")
        finally:
            os.environ.pop("LOG_FILE", None)
        filas = logger_mod.read_trades(ruta)
        assert len(filas) == 1
        assert float(filas[0]["pnl"]) == 0.0, f"pnl quedó como {filas[0]['pnl']!r}"
        assert "e-" not in filas[0]["pnl"], "no debe usar notación científica"
        assert filas[0]["cost"] == "", "cost ausente debe quedar vacío"


def test_migracion_de_cabecera_vieja():
    with tempfile.TemporaryDirectory() as d:
        ruta = os.path.join(d, "t.csv")
        with open(ruta, "w", newline="", encoding="utf-8") as f:
            f.write("timestamp,action,symbol,price,quantity,cost,revenue,pnl\n")
            f.write("2026-01-01T00:00:00,BUY,BTCUSDT,100,1,100,,\n")
        logger_mod._preparar(ruta)
        filas = logger_mod.read_trades(ruta)
        assert len(filas) == 1
        assert "reason" in filas[0] and filas[0]["action"] == "BUY"
        assert filas[0]["cost"] == "100", "la migración no debe perder datos"


# ---------------------------------------------------------------------- backtest

def _candles(opens, highs, lows, closes):
    filas = [[1_700_000_000_000 + i * 3_600_000, o, h, l, c]
             for i, (o, h, l, c) in enumerate(zip(opens, highs, lows, closes))]
    return Candles(filas)


class SenalFija:
    """Estrategia de prueba: compra en las velas indicadas."""

    def __init__(self, indices_compra, indices_venta=()):
        self.c, self.v = set(indices_compra), set(indices_venta)

    def signals(self, closes):
        n = len(closes)
        return (np.array([i in self.c for i in range(n)]),
                np.array([i in self.v for i in range(n)]))


def test_backtest_entra_al_cierre_de_la_vela_de_senal():
    precios = [100.0] * 6
    c = _candles(precios, precios, precios, precios)
    trades, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.5, capital=1000.0,
                                fee_rate=0.0, slippage=0.0, risk_pct=1.0,
                                min_notional=0.0)
    # sin salida no hay trade cerrado, pero el capital debe seguir intacto
    assert trades == []


def test_backtest_descuenta_comisiones_y_slippage():
    # sube y después cae: entra en la vela 1 y sale por trailing
    opens = [100, 100, 110, 90, 90]
    highs = [100, 100, 110, 110, 90]
    lows = [100, 100, 100, 90, 90]
    closes = [100, 100, 110, 95, 90]
    c = _candles(opens, highs, lows, closes)

    sin_costos, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.05, capital=1000.0,
                                    fee_rate=0.0, slippage=0.0, risk_pct=1.0, min_notional=0.0)
    con_costos, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.05, capital=1000.0,
                                    fee_rate=0.001, slippage=0.0005, risk_pct=1.0,
                                    min_notional=0.0)
    assert sin_costos and con_costos
    assert con_costos[0].pnl < sin_costos[0].pnl, "las comisiones deben empeorar el resultado"
    assert con_costos[0].fees > 0


def test_backtest_hueco_a_la_baja_sale_a_la_apertura():
    # entra a 100, sube a 110, y la vela siguiente ABRE en 80 (por debajo del stop)
    opens = [100, 100, 110, 80]
    highs = [100, 100, 110, 82]
    lows = [100, 100, 105, 78]
    closes = [100, 100, 110, 80]
    c = _candles(opens, highs, lows, closes)
    trades, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.05, capital=1000.0,
                                fee_rate=0.0, slippage=0.0, risk_pct=1.0, min_notional=0.0)
    assert len(trades) == 1
    assert trades[0].reason == "trailing_stop_gap"
    assert abs(trades[0].exit_price - 80.0) < 1e-9, "debe salir al precio de apertura, no al stop"


def test_backtest_asume_que_el_stop_pega_antes_que_el_objetivo():
    # una vela que toca stop y objetivo: se asume el caso malo
    opens = [100, 100, 100]
    highs = [100, 100, 130]
    lows = [100, 100, 80]
    closes = [100, 100, 120]
    c = _candles(opens, highs, lows, closes)
    trades, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.05, capital=1000.0,
                                take_profit=0.10, fee_rate=0.0, slippage=0.0,
                                risk_pct=1.0, min_notional=0.0)
    assert len(trades) == 1 and trades[0].reason == "trailing_stop"


def test_backtest_no_mira_el_futuro_para_el_stop():
    """El stop no puede dispararse en la misma vela en la que se entró."""
    opens = [100, 100, 100]
    highs = [100, 100, 100]
    lows = [100, 50, 100]      # mínimo brutal en la vela de entrada
    closes = [100, 100, 100]
    c = _candles(opens, highs, lows, closes)
    trades, _, _ = run_backtest(c, SenalFija([1]), trailing_stop=0.05, capital=1000.0,
                                fee_rate=0.0, slippage=0.0, risk_pct=1.0, min_notional=0.0)
    assert trades == [], "el mínimo de la vela de entrada es anterior a la entrada"


def test_backtest_entry_from_bloquea_entradas_de_calentamiento():
    precios = [100.0] * 8
    c = _candles(precios, precios, precios, precios)
    sin_tope, _, _ = run_backtest(c, SenalFija([1, 5]), trailing_stop=0.5, capital=1000.0,
                                  fee_rate=0.0, slippage=0.0, risk_pct=1.0,
                                  min_notional=0.0, exit_on_cross=False)
    con_tope, _, _ = run_backtest(c, SenalFija([1, 5]), trailing_stop=0.5, capital=1000.0,
                                  fee_rate=0.0, slippage=0.0, risk_pct=1.0,
                                  min_notional=0.0, entry_from=4)
    assert sin_tope == [] and con_tope == []  # ninguna cierra, pero no debe romper


# --------------------------------------------------------------------- el bot

def _correr(fn):
    """Ejecuta una prueba del bot dentro de un directorio temporal."""
    previo = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            fn()
        finally:
            os.chdir(previo)


def test_bot_ignora_la_vela_en_curso():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 10 + [200.0], price=200.0,
                         balances={'USDT': 1000.0, 'BTC': 0.0})
        b = nuevo_bot(cli)
        closes, ts = b._velas_cerradas()
        assert len(closes) == 10 and all(c == 100.0 for c in closes)
        # con la vela en curso incluida habría un cruce falso
        assert b.strat.should_buy([100.0] * 10 + [200.0]) is True
        assert b.strat.should_buy(closes) is False
        b._intentar_compra(closes, ts, 200.0, 1000.0)
        assert cli.llamadas == []
    _correr(cuerpo)


BUY_OK = {'orderId': 1, 'executedQty': '1.00000000', 'cummulativeQuoteQty': '100.00000000',
          'fills': [{'commission': '0.00100000', 'commissionAsset': 'BTC',
                     'qty': '1.00000000', 'price': '100.00'}]}
SELL_OK = {'orderId': 2, 'executedQty': '0.99900000', 'cummulativeQuoteQty': '96.90300000',
           'fills': [{'commission': '0.09690300', 'commissionAsset': 'USDT',
                      'qty': '0.99900000', 'price': '97.00'}]}


def test_bot_compra_descontando_comision_en_base():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 8 + [200.0, 200.0], price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.0}, buy=BUY_OK)
        b = nuevo_bot(cli)
        closes, ts = b._velas_cerradas()
        assert b.strat.should_buy(closes) is True
        b._intentar_compra(closes, ts, 100.0, 1000.0)
        assert ('BUY', '1.00000') in cli.llamadas
        assert abs(b.state['qty'] - 0.999) < 1e-12, "debe restar la comisión cobrada en BTC"
        assert b.state['cost'] == 100.0
        assert b.state['entry_price'] == 100.0
        assert b.state['pending_buy'] is None
        assert b.state['last_signal_candle'] == ts
    _correr(cuerpo)


def test_bot_vende_sin_exceder_el_balance_libre():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 8 + [200.0, 200.0], price=97.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999},
                         buy=BUY_OK, sell=SELL_OK)
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0})
        closes, _ = b._velas_cerradas()
        b._gestionar_posicion(97.0, closes)   # máximo 100, stop 98 -> vende
        ventas = [c for c in cli.llamadas if c[0] == 'SELL']
        assert ventas, "debería haber vendido"
        assert float(ventas[0][1]) <= 0.999, "no puede pedir más de lo que hay libre"
        assert ventas[0][1] == "0.99900"

        filas = logger_mod.read_trades("trades.csv")
        pnl = float(filas[-1]["pnl"])
        esperado = 96.903 - 0.096903 - 100.0
        assert abs(pnl - esperado) < 1e-9, f"pnl={pnl} esperado={esperado}"
        assert b.state['qty'] == 0.0
    _correr(cuerpo)


def test_bot_no_recompra_en_la_misma_vela_que_vendio():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 8 + [200.0, 200.0], price=97.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999},
                         buy=BUY_OK, sell=SELL_OK)
        b = nuevo_bot(cli)
        closes, ts = b._velas_cerradas()
        b._intentar_compra(closes, ts, 100.0, 1000.0)
        cli.balances['BTC'] = 0.999
        b._gestionar_posicion(97.0, closes)
        cli.llamadas.clear()
        b._intentar_compra(closes, ts, 100.0, 1000.0)
        assert cli.llamadas == [], "no debe recomprar sobre la misma señal"
    _correr(cuerpo)


def test_bot_resetea_si_la_posicion_se_vendio_por_fuera():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.0})
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0})
        assert b._reconcile() is True
        assert b.state['qty'] == 0.0
        assert any("no la tiene" in m for m in b.logs)
    _correr(cuerpo)


def test_bot_cuenta_el_balance_bloqueado_en_el_stop():
    def cuerpo():
        # todo el BTC está bloqueado en la orden stop: sigue siendo la posición
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': (0.0, 0.999)})
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0},
                      cfg={"stop_on_exchange": True})
        assert b._reconcile() is True
        assert abs(b.state['qty'] - 0.999) < 1e-12, "no debe darla por vendida"
    _correr(cuerpo)


def test_bot_migra_el_esquema_viejo():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.5})
        b = nuevo_bot(cli, estado={"btc_balance": 0.5, "entry_price": 90.0,
                                   "highest_price_since_buy": 95.0})
        assert b.state['qty'] == 0.5
        assert b._reconcile() is True
        assert b.state['qty'] == 0.5
    _correr(cuerpo)


def test_bot_recupera_una_compra_a_medias():
    def cuerpo():
        trades = [{'isBuyer': True, 'qty': '1.00000000', 'quoteQty': '100.00000000',
                   'commission': '0.00100000', 'commissionAsset': 'BTC'}]
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 900.0, 'BTC': 0.999}, my_trades=trades)
        b = nuevo_bot(cli, estado={"pending_buy": {"ts": 1_700_000_000_000, "qty": 1.0}})
        assert b._reconcile() is True
        assert abs(b.state['qty'] - 0.999) < 1e-12
        assert b.state['cost'] == 100.0 and b.state['entry_price'] == 100.0
        assert b.state['pending_buy'] is None
    _correr(cuerpo)


def test_bot_no_adopta_btc_que_no_compro():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 2.5})
        b = nuevo_bot(cli)
        assert b._reconcile() is True
        assert b.state['qty'] == 0.0
        assert any("NO gestiona" in m for m in b.logs)
    _correr(cuerpo)


def test_bot_se_destraba_si_el_resto_es_polvo():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.00002})
        b = nuevo_bot(cli, estado={"qty": 0.00002, "entry_price": 100.0, "cost": 0.002,
                                   "highest_price_since_buy": 100.0})
        b._vender_a_mercado("trailing_stop")
        assert [c for c in cli.llamadas if c[0] == 'SELL'] == []
        assert b.state['qty'] == 0.0, "no debe quedar trabado para siempre"
    _correr(cuerpo)


def test_bot_coloca_el_stop_en_el_exchange():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999})
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0},
                      cfg={"stop_on_exchange": True})
        assert b._colocar_stop(100.0) is True
        creadas = [c for c in cli.llamadas if c[0] == 'CREATE']
        assert creadas, "debería haber creado la orden stop"
        params = creadas[0][1]
        assert params['side'] == 'SELL' and params['type'] == 'STOP_LOSS_LIMIT'
        assert abs(float(params['stopPrice']) - 98.0) < 1e-9
        # el límite va por debajo del disparo para que llegue a ejecutarse
        assert float(params['price']) < float(params['stopPrice'])
        assert b.state['stop_order_id'] == 9001
    _correr(cuerpo)


def test_bot_detecta_que_el_stop_se_ejecuto():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=97.0,
                         balances={'USDT': 1000.0, 'BTC': 0.0},
                         my_trades=[{'commission': '0.09690300', 'commissionAsset': 'USDT'}])
        cli.orders[9001] = {'orderId': 9001, 'status': 'FILLED',
                            'executedQty': '0.99900000',
                            'cummulativeQuoteQty': '96.90300000'}
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0,
                                   "stop_order_id": 9001, "stop_price": 98.0},
                      cfg={"stop_on_exchange": True})
        assert b._revisar_stop() is True
        assert b.state['qty'] == 0.0 and b.state['stop_order_id'] is None
        filas = logger_mod.read_trades("trades.csv")
        assert filas[-1]["action"] == "SELL" and filas[-1]["reason"] == "trailing_stop"
        pnl = float(filas[-1]["pnl"])
        assert abs(pnl - (96.903 - 0.096903 - 100.0)) < 1e-9
    _correr(cuerpo)


def test_bot_sube_el_stop_al_hacer_maximos():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=110.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999})
        cli.orders[9001] = {'orderId': 9001, 'status': 'NEW'}
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 110.0,
                                   "stop_order_id": 9001, "stop_price": 98.0},
                      cfg={"stop_on_exchange": True})
        b._trail_stop(110.0)
        assert ('CANCEL', 9001) in cli.llamadas, "debe cancelar el stop viejo"
        creadas = [c for c in cli.llamadas if c[0] == 'CREATE']
        assert creadas and abs(float(creadas[0][1]['stopPrice']) - 107.8) < 1e-9
    _correr(cuerpo)


def test_bot_no_cancela_el_stop_si_el_nuevo_quedaria_sobre_el_precio():
    """Un stop de venta por encima del precio se dispararía al instante y
    Binance lo rechaza. Hay que comprobarlo ANTES de cancelar el que está
    puesto: cancelar y después no poder recolocar deja la posición desnuda."""
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999})
        cli.orders[9001] = {'orderId': 9001, 'status': 'NEW'}
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   # con trailing 2% el stop saldría en 102.9 > precio 100
                                   "highest_price_since_buy": 105.0,
                                   "stop_order_id": 9001, "stop_price": 98.0},
                      cfg={"stop_on_exchange": True})
        b._trail_stop(100.0)
        assert cli.llamadas == [], f"no debía tocar nada: {cli.llamadas}"
        assert b.state['stop_order_id'] == 9001, "el stop existente debe seguir puesto"
        assert any("por encima" in m for m in b.logs)
    _correr(cuerpo)


def test_bot_avisa_si_queda_sin_stop_al_recolocar():
    """Si el viejo ya se canceló y el nuevo no entra, hay que gritar."""
    def cuerpo():
        # el balance libre es polvo: _colocar_stop no va a poder con el mínimo
        cli = FakeClient(closes=[100.0] * 11, price=110.0,
                         balances={'USDT': 1000.0, 'BTC': 0.00001})
        cli.orders[9001] = {'orderId': 9001, 'status': 'NEW'}
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 110.0,
                                   "stop_order_id": 9001, "stop_price": 98.0},
                      cfg={"stop_on_exchange": True})
        enviados = []
        b.notifier.send = lambda texto, **kw: (enviados.append((texto, kw)), True)[1]

        b._trail_stop(110.0)

        assert ('CANCEL', 9001) in cli.llamadas, "debía cancelar el viejo"
        assert b.state['stop_order_id'] is None
        assert enviados, "debía mandar una alerta"
        texto, kw = enviados[0]
        assert "SIN protección" in texto, texto
        assert kw.get("nivel") == "alert"
        assert any("SIN protección" in m for m in b.logs)
    _correr(cuerpo)


def test_bot_no_mueve_el_stop_por_diferencias_irrelevantes():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999})
        cli.orders[9001] = {'orderId': 9001, 'status': 'NEW'}
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0,
                                   "stop_order_id": 9001, "stop_price": 98.0},
                      cfg={"stop_on_exchange": True})
        b._trail_stop(100.0)
        assert cli.llamadas == [], "no debe gastar llamadas si el stop no cambió"
    _correr(cuerpo)


def test_bot_frenado_no_abre_posiciones():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 8 + [200.0, 200.0], price=100.0,
                         balances={'USDT': 1000.0, 'BTC': 0.0}, buy=BUY_OK)
        b = nuevo_bot(cli, estado={"halted": True, "halt_reason": "drawdown: prueba"})
        closes, ts = b._velas_cerradas()
        assert b.strat.should_buy(closes) is True, "la señal existe..."
        b._intentar_compra(closes, ts, 100.0, 1000.0)
        assert cli.llamadas == [], "...pero el freno de riesgo debe impedir la compra"
        assert any("gestión de riesgo" in m for m in b.logs)
    _correr(cuerpo)


def test_bot_take_profit_cierra_la_posicion():
    def cuerpo():
        cli = FakeClient(closes=[100.0] * 11, price=105.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999},
                         sell={'orderId': 3, 'executedQty': '0.99900000',
                               'cummulativeQuoteQty': '104.89500000',
                               'fills': [{'commission': '0.10489500',
                                          'commissionAsset': 'USDT'}]})
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 105.0},
                      cfg={"take_profit": 0.04})
        closes, _ = b._velas_cerradas()
        b._gestionar_posicion(105.0, closes)
        filas = logger_mod.read_trades("trades.csv")
        assert filas[-1]["reason"] == "take_profit"
        assert float(filas[-1]["pnl"]) > 0
    _correr(cuerpo)


def test_bot_salida_por_cruce_bajista():
    def cuerpo():
        # cruce a la baja en la última vela cerrada
        cierres = [200.0] * 8 + [100.0, 100.0]
        cli = FakeClient(closes=cierres, price=99.0,
                         balances={'USDT': 1000.0, 'BTC': 0.999},
                         sell={'orderId': 4, 'executedQty': '0.99900000',
                               'cummulativeQuoteQty': '98.90100000',
                               'fills': [{'commission': '0.09890100',
                                          'commissionAsset': 'USDT'}]})
        b = nuevo_bot(cli, estado={"qty": 0.999, "entry_price": 100.0, "cost": 100.0,
                                   "highest_price_since_buy": 100.0},
                      cfg={"exit_on_cross": True, "trailing_stop": 0.50})
        closes, _ = b._velas_cerradas()
        assert b.strat.should_sell(closes) is True
        b._gestionar_posicion(99.0, closes)
        filas = logger_mod.read_trades("trades.csv")
        assert filas[-1]["reason"] == "ma_cross"
    _correr(cuerpo)


# -------------------------------------------------------------------- analisis

def test_analisis_empareja_aunque_quede_una_compra_abierta():
    from analisis import cargar_trades
    with tempfile.TemporaryDirectory() as d:
        ruta = os.path.join(d, "t.csv")
        with open(ruta, "w", newline="", encoding="utf-8") as f:
            f.write(",".join(logger_mod.CABECERA) + "\n")
            f.write("2026-01-01T00:00:00,BUY,BTCUSDT,100,1,100,,,0.001,BTC,ma_cross\n")
            f.write("2026-01-01T01:00:00,SELL,BTCUSDT,110,1,,109.89,9.89,0.11,USDT,take_profit\n")
            f.write("2026-01-01T02:00:00,BUY,BTCUSDT,100,1,100,,,0.001,BTC,ma_cross\n")
        trades, abierta = cargar_trades(ruta)
        assert len(trades) == 1, "una compra sin venta no debe desalinear el resto"
        assert abierta is not None
        assert abs(trades[0].pnl - 9.89) < 1e-9
        # comisión de compra (en BTC) convertida a USDT + comisión de venta
        assert abs(trades[0].fees - (0.001 * 100 + 0.11)) < 1e-9
        assert trades[0].reason == "take_profit"


def test_analisis_tolera_filas_viejas_sin_revenue():
    from analisis import cargar_trades
    with tempfile.TemporaryDirectory() as d:
        ruta = os.path.join(d, "t.csv")
        with open(ruta, "w", newline="", encoding="utf-8") as f:
            f.write("timestamp,action,symbol,price,quantity,cost,revenue,pnl\n")
            f.write("2026-01-01T00:00:00,BUY,BTCUSDT,100,1,100,,\n")
            f.write("2026-01-01T01:00:00,SELL,BTCUSDT,110,1,,,\n")
        trades, _ = cargar_trades(ruta)
        assert len(trades) == 1
        assert abs(trades[0].revenue - 110.0) < 1e-9, "debe reconstruir revenue = precio * cantidad"


# -------------------------------------------------------------------- notifier

def _notifier(cfg=None):
    from notifier import Notifier
    logs = []
    return Notifier(cfg or {}, log=logs.append), logs


def test_notifier_sin_configurar_registra_pero_no_envia():
    n, logs = _notifier()
    assert n.configurado is False
    assert n.send("hola") is False
    assert logs and "hola" in logs[0]


def test_notifier_deduplica_por_clave():
    n, logs = _notifier()
    n.send("repetido", clave="k", cooldown=60)
    n.send("repetido", clave="k", cooldown=60)
    assert len(logs) == 1, "la segunda con la misma clave debe omitirse"
    n.send("otro", clave="distinta", cooldown=60)
    assert len(logs) == 2
    sin_clave = len(logs)
    n.send("suelto")
    n.send("suelto")
    assert len(logs) == sin_clave + 2, "sin clave no se deduplica"


def _con_requests_falso(post):
    """Sustituye temporalmente el módulo requests que usa el notificador."""
    import types
    previo = sys.modules.get("requests")
    falso = types.ModuleType("requests")
    falso.post = post
    sys.modules["requests"] = falso
    return previo


def _restaurar_requests(previo):
    if previo is not None:
        sys.modules["requests"] = previo
    else:
        sys.modules.pop("requests", None)


def test_notifier_no_propaga_errores_de_red():
    """Una alerta perdida es molesta; un bot caído por el notificador es peor."""
    def revienta(*a, **k):
        raise RuntimeError("sin red")
    previo = _con_requests_falso(revienta)
    try:
        n, logs = _notifier({"notify_telegram_token": "t", "notify_telegram_chat_id": "c"})
        assert n.activo is True
        assert n.send("algo") is False, "no debe propagar la excepción"
        assert any("sin red" in l for l in logs)
    finally:
        _restaurar_requests(previo)


def test_notifier_envia_cuando_esta_configurado():
    enviados = []

    class Respuesta:
        status_code = 200
        text = "ok"

    def post(url, json=None, timeout=None):
        enviados.append((url, json))
        return Respuesta()

    previo = _con_requests_falso(post)
    try:
        n, _ = _notifier({"notify_telegram_token": "TOK", "notify_telegram_chat_id": "42"})
        assert n.send("mensaje", nivel="alert") is True
        assert len(enviados) == 1
        url, cuerpo = enviados[0]
        assert "TOK" in url and cuerpo["chat_id"] == "42"
        assert cuerpo["text"].startswith("[ALERTA]")
    finally:
        _restaurar_requests(previo)


# ------------------------------------------------------------------------ edge

def _fila_edge(h, ventaja, t, n=200):
    return {"h": h, "n": n, "media_senal": ventaja, "media_base": 0.0,
            "ventaja": ventaja, "pos_senal": 0.5, "pos_base": 0.5,
            "t": t, "t_ajustado": t, "solape": 1.0}


def test_edge_corrige_el_t_por_solapamiento():
    """Con señales frecuentes y horizonte largo las ventanas de retorno se
    pisan: las observaciones no son independientes y el t sale inflado."""
    import numpy as np
    import edge
    from backtest import Candles

    class CadaN:
        def __init__(self, paso):
            self.paso = paso

        def signals(self, closes):
            c = np.zeros(len(closes), dtype=bool)
            c[::self.paso] = True
            return c, np.zeros(len(closes), dtype=bool)

    rng = np.random.RandomState(7)
    precios = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 2000)))
    filas_k = [[1_700_000_000_000 + i * 60000, p, p, p, p]
               for i, p in enumerate(precios)]
    c = Candles(filas_k)

    # señales cada 5 velas, horizonte 50 => cada ventana pisa a las 10 vecinas
    filas, _ = edge.analizar(c, CadaN(5), horizontes=(50,))
    f = filas[0]
    assert abs(f["solape"] - 10.0) < 0.1, f["solape"]
    assert abs(f["t_ajustado"] - f["t"] / np.sqrt(10.0)) < 1e-9
    assert abs(f["t_ajustado"]) < abs(f["t"]), "el t corregido debe ser menor"

    # con horizonte corto no hay solapamiento y el t no se toca
    filas, _ = edge.analizar(c, CadaN(5), horizontes=(1,))
    f = filas[0]
    assert f["solape"] == 1.0
    assert f["t_ajustado"] == f["t"]


def test_edge_el_veredicto_usa_el_t_corregido():
    """Un t crudo de 2.5 que corregido baja a 1.1 es ruido, no evidencia."""
    import edge
    fila = _fila_edge(50, 0.005, 2.5)
    fila["t_ajustado"] = 1.1
    fila["solape"] = 5.2
    texto = edge.formatear([fila], 300, 0.003)
    assert "no se distingue del ruido" in texto, texto
    etiqueta, _ = edge.veredicto_corto([fila], 0.003)
    assert etiqueta == "ruido", etiqueta


def test_edge_no_toma_un_t_no_significativo_como_evidencia():
    """El bug original: elegía el mayor 'ventaja' sin mirar el t, así que un
    t=0.29 se reportaba como 'hay algo de señal'."""
    import edge
    filas = [_fila_edge(5, -0.002, -2.7), _fila_edge(50, 0.0006, 0.29)]
    texto = edge.formatear(filas, 200, 0.003)
    assert "AL REVÉS" in texto, texto
    assert "hay algo de señal" not in texto


def test_edge_detecta_ventaja_real():
    import edge
    filas = [_fila_edge(10, 0.01, 3.5)]
    texto = edge.formatear(filas, 200, 0.003)
    assert "ventaja medible y suficiente" in texto


def test_edge_ventaja_que_no_paga_el_costo():
    import edge
    filas = [_fila_edge(10, 0.001, 3.5)]   # significativa pero < costo 0.3%
    texto = edge.formatear(filas, 200, 0.003)
    assert "no alcanza" in texto


def test_edge_ruido_es_ruido():
    import edge
    filas = [_fila_edge(5, 0.004, 1.2), _fila_edge(10, -0.001, -0.8)]
    texto = edge.formatear(filas, 200, 0.003)
    assert "no se distingue del ruido" in texto


def test_edge_no_mira_el_futuro():
    """El retorno se mide DESDE el cierre de la vela de la señal."""
    import numpy as np
    import edge
    from backtest import Candles

    class SenalEn:
        def __init__(self, posiciones):
            self.posiciones = set(posiciones)

        def signals(self, closes):
            c = np.zeros(len(closes), dtype=bool)
            for i in self.posiciones:
                c[i] = True
            return c, np.zeros(len(closes), dtype=bool)

    # analizar() pide al menos 5 señales para medir: se usan 5.
    # El precio sólo se mueve en la vela SIGUIENTE a cada señal (+10%).
    posiciones = [10, 20, 30, 40, 50]
    n_velas = 60
    precios = [100.0] * n_velas
    for i in range(1, n_velas):
        precios[i] = precios[i - 1] * (1.10 if (i - 1) in posiciones else 1.0)

    filas_k = [[1_700_000_000_000 + i * 60000, p, p, p, p]
               for i, p in enumerate(precios)]
    filas, n = edge.analizar(Candles(filas_k), SenalEn(posiciones), horizontes=(1,))
    assert n == len(posiciones)
    # Medido desde el cierre de la vela de la señal: +10%. Si mirara el futuro
    # (o midiera desde la vela previa) daría otra cosa.
    assert abs(filas[0]["media_senal"] - 0.10) < 1e-9, filas[0]["media_senal"]


# --------------------------------------------------------------------- monitor

MON_CFG = dict(CFG, stop_on_exchange=True, max_drawdown_pct=0.20,
               max_daily_loss_pct=0.05, poll_seconds=60)


def _csv_trades(ruta, pnls, precio=100.0):
    """Escribe un trades.csv con una operación cerrada por cada pnl."""
    with open(ruta, "w", newline="", encoding="utf-8") as f:
        f.write(",".join(logger_mod.CABECERA) + "\n")
        for i, pnl in enumerate(pnls):
            h = f"2026-01-{(i % 28) + 1:02d}T0{i % 10}:00:00+00:00"
            f.write(f"{h},BUY,BTCUSDT,{precio},1,{precio},,,0.001,BTC,ma_cross\n")
            f.write(f"{h},SELL,BTCUSDT,{precio + pnl},1,,{precio + pnl},{pnl},"
                    f"0.1,USDT,trailing_stop\n")


def _monitor(state=None, pnls=None, baseline=None, ahora=None):
    """Corre el monitor en un directorio temporal aislado."""
    import monitor as mon
    previo = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            with open("state.json", "w") as f:
                json.dump(state or {}, f)
            # El monitor lee el archivo que corresponde al modo: con testnet
            # activo es trades_testnet.csv, no trades.csv.
            _csv_trades(config_mod.trades_file(MON_CFG), pnls or [])
            ruta_base = "baseline.json"
            if baseline is not None:
                with open(ruta_base, "w") as f:
                    json.dump(baseline, f)
            hallazgos, informe = mon.revisar(MON_CFG, ruta_base,
                                             ahora if ahora is not None else time.time())
            return {h.clave: h for h in hallazgos}, informe
        finally:
            os.chdir(previo)


def test_monitor_detecta_bot_caido():
    ahora = time.time()
    claves, _ = _monitor(state={"heartbeat": ahora - 7200}, ahora=ahora)
    assert "bot_caido" in claves
    assert claves["bot_caido"].nivel == "alert"


def test_monitor_ve_el_bot_vivo():
    ahora = time.time()
    claves, _ = _monitor(state={"heartbeat": ahora - 30}, ahora=ahora)
    assert "bot_caido" not in claves
    assert claves["latido"].nivel == "ok"


def test_monitor_detecta_freno_de_riesgo():
    claves, informe = _monitor(state={"heartbeat": time.time(),
                                      "halted": True, "halt_reason": "drawdown: 22%"})
    assert claves["frenado"].nivel == "alert"
    assert "drawdown: 22%" in claves["frenado"].detalle
    assert informe["frenado"] is True


def test_monitor_detecta_posicion_sin_stop():
    claves, _ = _monitor(state={"heartbeat": time.time(), "qty": 0.5,
                                "stop_order_id": None})
    assert claves["posicion_desprotegida"].nivel == "alert"


def test_monitor_ok_si_la_posicion_tiene_stop():
    claves, _ = _monitor(state={"heartbeat": time.time(), "qty": 0.5,
                                "stop_order_id": 123, "stop_price": 98.0})
    assert "posicion_desprotegida" not in claves
    assert claves["posicion_protegida"].nivel == "ok"


def test_monitor_avisa_antes_de_llegar_al_tope_de_drawdown():
    # -19% con el tope en 20%: avisa, pero todavía no es alerta
    claves, _ = _monitor(state={"heartbeat": time.time(), "peak_equity": 1000.0,
                                "realized_pnl": -190.0})
    assert claves["drawdown"].nivel == "warn", claves["drawdown"].titulo


def test_monitor_alerta_al_superar_el_tope_de_drawdown():
    claves, _ = _monitor(state={"heartbeat": time.time(), "peak_equity": 1000.0,
                                "realized_pnl": -210.0})
    assert claves["drawdown"].nivel == "alert", claves["drawdown"].titulo


def test_monitor_no_se_queja_sin_drawdown():
    claves, _ = _monitor(state={"heartbeat": time.time(), "peak_equity": 1000.0,
                                "realized_pnl": 50.0})
    assert claves.get("drawdown") is None or claves["drawdown"].nivel == "ok"


def test_monitor_avisa_si_la_baseline_es_de_walk_forward():
    """El walk-forward optimiza parámetros por ventana: no son los del bot, así
    que la frecuencia esperada no aplica y dispararía divergencias falsas."""
    import monitor as mon
    base = {"symbol": "BTCUSDT", "interval": "1h", "params": {"walk_forward": True}}
    h = mon.revisar_baseline(base, MON_CFG)
    assert h.nivel == "warn" and h.clave == "baseline_walkforward"
    assert "--guardar-baseline" in h.detalle


def test_monitor_avisa_si_la_baseline_tiene_otros_parametros():
    import monitor as mon
    base = {"symbol": "BTCUSDT", "interval": "1h",
            "params": {"ma_fast": 25, "ma_slow": 60, "trailing_stop": 0.05}}
    h = mon.revisar_baseline(base, MON_CFG)
    assert h.nivel == "warn" and h.clave == "baseline_desalineada"
    assert "ma_fast" in h.detalle and "trailing_stop" in h.detalle


def test_monitor_avisa_si_la_baseline_es_de_otro_par():
    import monitor as mon
    base = {"symbol": "ETHUSDT", "interval": "4h",
            "params": {"ma_fast": MON_CFG["ma_fast"], "ma_slow": MON_CFG["ma_slow"],
                       "trailing_stop": MON_CFG["trailing_stop"]}}
    h = mon.revisar_baseline(base, MON_CFG)
    assert h.nivel == "warn"
    assert "symbol" in h.detalle and "interval" in h.detalle


def test_monitor_acepta_una_baseline_alineada():
    import monitor as mon
    base = {"symbol": MON_CFG["symbol"], "interval": MON_CFG["interval"],
            "params": {"ma_fast": MON_CFG["ma_fast"], "ma_slow": MON_CFG["ma_slow"],
                       "trailing_stop": MON_CFG["trailing_stop"]}}
    h = mon.revisar_baseline(base, MON_CFG)
    assert h.nivel == "ok", h.detalle


def test_monitor_sin_baseline_lo_dice():
    claves, _ = _monitor(state={"heartbeat": time.time()}, baseline=None)
    assert "sin_baseline" in claves


BASE = {"win_rate": 0.40, "mean_pnl_pct": -0.0014, "stdev_pnl_pct": 0.036,
        "trades_por_dia": 0.5, "n_trades": 200}


def test_monitor_no_compara_con_pocas_operaciones():
    claves, _ = _monitor(state={"heartbeat": time.time()},
                         pnls=[1.0, -1.0, 2.0], baseline=BASE)
    assert "pocas_operaciones" in claves, "con 3 operaciones cualquier diferencia es ruido"
    assert "divergencia_aciertos" not in claves


def test_monitor_no_marca_divergencia_si_coincide():
    # 10 ganadoras y 15 perdedoras: 40% de aciertos, igual que la línea base
    pnls = [3.4] * 10 + [-2.5] * 15
    claves, _ = _monitor(state={"heartbeat": time.time()}, pnls=pnls, baseline=BASE)
    assert "divergencia_aciertos" not in claves
    assert "divergencia_resultado" not in claves
    assert "sin_divergencia" in claves


def test_monitor_marca_divergencia_cuando_el_vivo_es_peor():
    # 25 perdedoras seguidas contra un 40% de aciertos esperado
    claves, informe = _monitor(state={"heartbeat": time.time()},
                               pnls=[-5.0] * 25, baseline=BASE)
    assert claves["divergencia_aciertos"].nivel == "alert"
    assert "divergencia_resultado" in claves
    assert informe["operaciones_cerradas"] == 25


def test_el_monitor_lee_telegram_del_entorno():
    """El monitor cargaba la config sin aplicar el entorno, así que no veía el
    token del .env: imprimía los hallazgos pero nunca alertaba. Es lo contrario
    de para lo que existe."""
    import inspect
    import monitor as mon
    for fn in (mon.revisar, mon.main):
        # Sin los comentarios: un comentario que explique el bug no debe hacer
        # fallar el test que lo vigila.
        codigo = "\n".join(l.split("#", 1)[0]
                           for l in inspect.getsource(fn).splitlines())
        assert "aplicar_entorno=False" not in codigo, (
            f"{fn.__name__} no debe ignorar el entorno: el token vive en el .env")

    guardadas = {v: os.environ.get(v)
                 for v in ("NOTIFY_TELEGRAM_TOKEN", "NOTIFY_TELEGRAM_CHAT_ID")}
    try:
        os.environ["NOTIFY_TELEGRAM_TOKEN"] = "123:token"
        os.environ["NOTIFY_TELEGRAM_CHAT_ID"] = "456"
        from notifier import Notifier
        cfg = config_mod.load_config()
        assert Notifier(cfg).configurado is True, "el monitor debe ver el token del .env"
    finally:
        for v, valor in guardadas.items():
            os.environ.pop(v, None)
            if valor is not None:
                os.environ[v] = valor


def test_monitor_solo_notifica_lo_importante():
    import monitor as mon
    n, logs = _notifier()
    hallazgos = [mon.Hallazgo("ok", "a", "todo bien"),
                 mon.Hallazgo("info", "b", "dato"),
                 mon.Hallazgo("warn", "c", "ojo"),
                 mon.Hallazgo("alert", "d", "urgente")]
    enviados = mon.notificar(hallazgos, n)
    assert enviados == 0, "sin Telegram configurado no envía"
    assert len(logs) == 2, "sólo los warn y alert llegan al notificador"



# ------------------------------------------------- estrategias alternativas

def test_todas_las_estrategias_producen_senales():
    import strategy as st
    rng = np.random.RandomState(3)
    cierres = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 900)))
    for nombre in sorted(st.ESTRATEGIAS):
        s = st.crear(nombre)
        compras, ventas = s.signals(cierres)
        assert compras.dtype == bool and ventas.dtype == bool, nombre
        assert compras.size == len(cierres), nombre
        assert compras.sum() > 0, f"{nombre} no generó ninguna compra"
        assert isinstance(s.should_buy(cierres), bool), nombre


def test_estrategias_sin_historia_no_dan_senal():
    import strategy as st
    for nombre in sorted(st.ESTRATEGIAS):
        s = st.crear(nombre)
        cortas = [100.0, 101.0, 102.0]
        assert s.should_buy(cortas) is False, nombre
        assert s.should_sell(cortas) is False, nombre


def test_breakout_no_mira_la_vela_actual():
    """El máximo debe ser de las velas ANTERIORES: si incluyera la actual, el
    precio nunca podría superar su propio máximo y no habría señal nunca."""
    from strategy import DonchianBreakout
    # plano en 100 y un salto a 110 en la última vela: eso es un breakout
    cierres = [100.0] * 30 + [110.0]
    compras, _ = DonchianBreakout(periodo=20, salida=10).signals(cierres)
    assert bool(compras[-1]) is True


def test_reversion_compra_en_la_caida_no_en_el_rebote():
    from strategy import ReversionMedia
    # 60 velas en 100 y una caída del 5%: cruza el umbral del 3%
    cierres = [100.0] * 60 + [95.0]
    compras, _ = ReversionMedia(periodo=50, umbral=0.03).signals(cierres)
    assert bool(compras[-1]) is True


def test_rsi_entre_0_y_100():
    from strategy import rsi
    rng = np.random.RandomState(11)
    cierres = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 300)))
    valor = rsi(cierres, 14)
    finitos = valor[~np.isnan(valor)]
    assert finitos.size > 200
    assert finitos.min() >= 0.0 and finitos.max() <= 100.0


def test_parse_params_convierte_tipos():
    from strategy import parse_params
    p = parse_params(["periodo=14", "umbral=0.03", "modo=rapido"])
    assert p == {"periodo": 14, "umbral": 0.03, "modo": "rapido"}
    assert isinstance(p["periodo"], int) and isinstance(p["umbral"], float)
    for malo in (["sinigual"], ["=5"]):
        try:
            parse_params(malo)
        except ValueError:
            continue
        raise AssertionError(f"{malo} debería fallar")


def test_crear_valida_nombre_y_parametros():
    from strategy import crear
    for malo in (dict(nombre="inexistente"),
                 dict(nombre="rsi", bajo=90, alto=10),
                 dict(nombre="reversion", umbral=5.0)):
        nombre = malo.pop("nombre")
        try:
            crear(nombre, **malo)
        except ValueError:
            continue
        raise AssertionError(f"crear({nombre}, {malo}) debería fallar")


# ---------------------------------------------------------------------- runner

# ------------------------------------------------- tendencia y simulación

DIA = 86_400_000


def test_tendencia_es_un_estado_y_no_un_cruce():
    from strategy import Tendencia
    s = Tendencia(3)
    compras, ventas = s.signals([10.0, 10.0, 10.0, 12.0, 13.0, 5.0])
    assert list(compras) == [False, False, False, True, True, False]
    assert list(ventas) == [False, False, False, False, False, True]


def test_desde_config_elige_la_estrategia():
    from strategy import desde_config, Tendencia
    assert isinstance(desde_config({"ma_fast": 3, "ma_slow": 5}), MovingAverageCrossover)
    t = desde_config({"estrategia": "tendencia", "tendencia_periodo": 80})
    assert isinstance(t, Tendencia) and t.periodo == 80
    try:
        desde_config({"estrategia": "rsi"})
    except ValueError:
        return
    raise AssertionError("una estrategia no operable debe fallar")


def test_backtest_tendencia_sale_por_senal_y_cierra_al_final():
    from strategy import Tendencia
    p = [10.0, 10.0, 10.0, 12.0, 13.0, 9.0, 9.0, 14.0, 15.0]
    c = _candles(p, p, p, p)
    kw = dict(trailing_stop=0.9, capital=1000.0, fee_rate=0.0, slippage=0.0,
              risk_pct=1.0, min_notional=0.0)
    abiertos, _, _ = run_backtest(c, Tendencia(3), **kw)
    assert [t.reason for t in abiertos] == ["tendencia"]
    cerrados, _, _ = run_backtest(c, Tendencia(3), cerrar_al_final=True, **kw)
    assert [t.reason for t in cerrados] == ["tendencia", "fin_de_datos"]
    assert abs(cerrados[-1].exit_price - 15.0) < 1e-9


def test_cache_baja_la_historia_anterior_que_falta():
    import binance.client
    import time as _t
    import backtest as bt
    hoy = int(_t.time() * 1000) // DIA * DIA

    class Publico:
        def get_klines(self, symbol, interval, startTime, endTime, limit):
            ini = -(-startTime // DIA) * DIA
            return [[t, "1", "1", "1", "1"]
                    for t in range(ini, min(endTime, hoy) + 1, DIA)][:limit]

    def cuerpo():
        previo = binance.client.Client
        binance.client.Client = Publico
        try:
            bt.descargar_klines("X", "1d", 100, log=lambda *a: None)
            c = bt.descargar_klines("X", "1d", 1500, log=lambda *a: None)
        finally:
            binance.client.Client = previo
        assert len(c) >= 1499, f"sólo devolvió {len(c)}"
        assert set(np.diff(c.open_time)) == {DIA}, "quedaron huecos o duplicados"
    _correr(cuerpo)


class MercadoFalso:
    """Datos públicos de un mercado de velas diarias, con reloj propio.

    Cada día abre en el cierre anterior, y su mínimo ocurre en el minuto 5."""

    def __init__(self, closes, lows, arranque):
        self.closes, self.lows = closes, lows
        self.ms = arranque * DIA + 30_000

    def reloj(self):
        return self.ms / 1000

    def _apertura(self, d):
        return self.closes[d - 1] if d else self.closes[0]

    def ping(self):
        return {}

    def get_server_time(self):
        import time as _t
        return {"serverTime": int(_t.time() * 1000)}

    def get_symbol_info(self, symbol):
        return json.loads(json.dumps(SYMBOL_INFO))

    def get_symbol_ticker(self, symbol):
        return {"price": repr(float(self._apertura(self.ms // DIA)))}

    def get_klines(self, symbol, interval, limit=500, startTime=None):
        hoy = self.ms // DIA
        if interval == "1d":
            return [[d * DIA, 0, 0, 0, repr(float(self.closes[min(d, len(self.closes) - 1)]))]
                    for d in range(max(0, hoy + 1 - limit), hoy + 1)]
        velas = []
        for d in range(startTime // DIA, hoy + 1):
            t = d * DIA + 5 * 60_000
            if startTime <= t <= self.ms and d < len(self.lows):
                a = repr(float(self._apertura(d)))
                velas.append([t, a, a, repr(float(self.lows[d])), a])
        # Una vela tranquila al final, para que la revisión avance hasta ahora.
        t = self.ms // 60_000 * 60_000 - 60_000
        if t >= startTime and (not velas or t > velas[-1][0]):
            velas.append([t, "1e9", "1e9", "1e9", "1e9"])
        return velas[:limit]


def _simular(mercado, capital=1000.0, minutos=(10,), dias=None, periodo=5):
    """Corre Bot.run() completo sobre el mercado falso y devuelve el bot."""
    import config as cfgmod
    import main as main_mod
    import simulador as sim
    fin = dias if dias is not None else len(mercado.closes)

    class Evento:
        """En vez de esperar, adelanta el reloj: a los 30s de abrir cada día y
        después en los `minutos` pedidos."""
        def __init__(self):
            self.cola = []

        def is_set(self):
            return mercado.ms // DIA > fin

        def set(self):
            pass

        def wait(self, _):
            if not self.cola:
                d = mercado.ms // DIA
                self.cola = [d * DIA + m * 60_000 for m in minutos] + [(d + 1) * DIA + 30_000]
            mercado.ms = self.cola.pop(0)
            return False

    cfg = cfgmod.config_simulacion(cfgmod.get_default_config(), "BTCUSDT", capital)
    cfg.update(tendencia_periodo=periodo, trailing_stop=0.25, notify_enabled=False)
    original = sim.ClienteSimulado
    sim.ClienteSimulado = lambda s, c: original(s, c, publico=mercado, reloj=mercado.reloj)
    try:
        b = main_mod.Bot(cfg=cfg)
        b.logs = []
        b._log = lambda m: b.logs.append(str(m))
        b.stop_event = Evento()
        b.run()
    finally:
        sim.ClienteSimulado = original
    return b


def test_bot_simulado_opera_igual_que_el_backtest():
    """La prueba de fondo: Bot.run() y run_backtest() deciden lo mismo."""
    from strategy import Tendencia
    from analisis import cargar_trades
    vistos = set()
    for semilla in range(4):
        rng = np.random.RandomState(semilla)
        closes = 100 * np.exp(np.cumsum(rng.normal(0.002, 0.05, 250)))
        abre = np.r_[closes[0], closes[:-1]]
        lows = np.minimum(abre, closes) * (1 - (rng.rand(250) < 0.08) * 0.28)
        highs = np.maximum(abre, closes)
        filas = [[d * DIA, abre[d], highs[d], lows[d], closes[d]] for d in range(250)]
        esperado, _, _ = run_backtest(Candles(filas), Tendencia(5), trailing_stop=0.25,
                                      capital=1000.0, risk_pct=0.95)

        def cuerpo():
            _simular(MercadoFalso(closes, lows, arranque=4))
            reales, _ = cargar_trades(os.path.join("simulacion", "trades_BTCUSDT.csv"))
            assert len(reales) == len(esperado), (semilla, len(reales), len(esperado))
            for r, e in zip(reales, esperado):
                assert r.reason == e.reason.replace("_gap", ""), (semilla, r, e)
                assert abs(r.entry_price / e.entry_price - 1) < 1e-3, (semilla, r, e)
                assert abs(r.pnl_pct - e.pnl_pct) < 1e-3, (semilla, r, e)
                vistos.add(r.reason)
        _correr(cuerpo)
    assert vistos == {"tendencia", "trailing_stop"}, vistos


def test_stop_con_el_bot_apagado_se_contabiliza_al_volver():
    def cuerpo():
        closes = [100.0] * 5 + [110.0] * 10
        lows = list(closes)
        m = MercadoFalso(closes, lows, arranque=6)
        b = _simular(m, dias=7)
        assert b.state["qty"] > 0, "debía estar comprado"
        m.lows[9] = 50.0                     # derrumbe con el bot apagado
        m.ms = 10 * DIA + 30_000
        b = _simular(m, dias=9)              # sólo arranca y reconcilia
        assert b.state["qty"] == 0.0
        assert b.state["realized_pnl"] < -200, "la pérdida quedó sin registrar"
        assert not any("fuera del bot" in l for l in b.logs)
    _correr(cuerpo)


def _cliente_sim(mercado, **kw):
    from simulador import ClienteSimulado
    return ClienteSimulado("BTCUSDT", 1000.0, publico=mercado, reloj=mercado.reloj, **kw)


def test_simulado_cobra_comision_y_persiste():
    def cuerpo():
        m = MercadoFalso([100.0] * 10, [100.0] * 10, arranque=2)
        c = _cliente_sim(m, slippage=0.0)
        c.order_market_buy("BTCUSDT", "5")
        assert abs(c.cuenta["saldos"]["BTC"] - 4.995) < 1e-9
        c = _cliente_sim(m, slippage=0.0)    # reinicio
        assert abs(c.cuenta["saldos"]["USDT"] - 500.0) < 1e-9
        c.order_market_sell("BTCUSDT", "4.995")
        assert abs(c.cuenta["saldos"]["USDT"] - (500 + 499.5 * 0.999)) < 1e-9
        for fn, q in ((c.order_market_buy, "50"), (c.order_market_sell, "1")):
            try:
                fn("BTCUSDT", q)
            except BinanceAPIException as e:
                assert e.code == -2010
            else:
                raise AssertionError("operó sin saldo")
    _correr(cuerpo)


def test_simulado_el_stop_no_mira_precios_anteriores_a_la_orden():
    def cuerpo():
        m = MercadoFalso([100.0] * 10, [100.0, 100.0, 50.0] + [100.0] * 7, arranque=2)
        m.ms = 2 * DIA + 5 * 60_000 + 20_000  # dentro del minuto del derrumbe
        c = _cliente_sim(m)
        c.order_market_buy("BTCUSDT", "5")
        o = c.create_order("BTCUSDT", "SELL", "STOP_LOSS", "4.9", "80")
        assert c.get_asset_balance("BTC")["locked"] == "4.9"
        m.ms += 3_600_000
        assert c.get_order("BTCUSDT", o["orderId"])["status"] == "NEW"
        m.lows[4] = 70.0
        m.ms = 5 * DIA
        lleno = c.get_order("BTCUSDT", o["orderId"])
        assert lleno["status"] == "FILLED"
        assert abs(float(lleno["fills"][0]["price"]) - 80 * 0.9995) < 1e-9
        try:
            c.cancel_order("BTCUSDT", o["orderId"])
        except BinanceAPIException as e:
            assert e.code == -2011
        else:
            raise AssertionError("canceló una orden ya ejecutada")
    _correr(cuerpo)


def test_la_simulacion_no_usa_credenciales_ni_archivos_reales():
    import config as cfgmod
    base = cfgmod.get_default_config()
    base.update(testnet=False, api_key="REAL", api_secret="REAL")
    cfg = cfgmod.config_simulacion(base, "ETHUSDT")
    assert cfgmod.modo(cfg) == "simulado"
    assert cfgmod.trades_file(cfg) == os.path.join("simulacion", "trades_ETHUSDT.csv")
    assert cfgmod.state_file(cfg) == os.path.join("simulacion", "state_ETHUSDT.json")
    assert cfgmod.state_file(base) == "state.json"
    assert "simulado" not in base, "no debe modificar la configuración del usuario"

    def cuerpo():
        import main as main_mod
        previo = main_mod.Client
        def prohibido(*a, **k):
            raise AssertionError("la simulación creó un cliente con claves")
        main_mod.Client = prohibido
        try:
            m = MercadoFalso([100.0] * 5 + [110.0] * 5, [100.0] * 10, arranque=6)
            _simular(m, dias=7)
        finally:
            main_mod.Client = previo
        assert not os.path.exists("state.json") and not os.path.exists("trades.csv")
    _correr(cuerpo)


def test_resumen_de_la_simulacion():
    from simulador import resumen
    cuenta = {"symbol": "BTCUSDT", "capital": 1000.0, "precio_inicio": 100.0,
              "saldos": {"BTC": 5.0, "USDT": 500.0}, "operaciones": [{"isBuyer": True}]}
    r = resumen(cuenta, 120.0, fee_rate=0.0, slippage=0.0)
    assert abs(r["capital"] - 1100) < 1e-9 and abs(r["mantener"] - 1200) < 1e-9
    assert r["comprado"] and r["cerradas"] == 0


def main():
    pruebas = [(n, f) for n, f in sorted(globals().items())
               if n.startswith("test_") and callable(f)]
    fallos = []
    for nombre, fn in pruebas:
        try:
            fn()
            print(f"  OK    {nombre}")
        except AssertionError as e:
            print(f"  FALLA {nombre}: {e}")
            fallos.append(nombre)
        except Exception as e:
            import traceback
            print(f"  ERROR {nombre}: {type(e).__name__}: {e}")
            traceback.print_exc()
            fallos.append(nombre)
    print("\n" + "=" * 60)
    if fallos:
        print(f"FALLARON {len(fallos)} de {len(pruebas)}: {fallos}")
        return 1
    print(f"PASARON las {len(pruebas)} pruebas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
