# main.py
import json
import math
import os
import sys
import traceback
import time
import threading

from binance.client import Client
from binance.exceptions import BinanceAPIException, BinanceRequestException

from config import (load_config, validate_config, active_keys, trades_file, state_file,
                    modo)
from strategy import desde_config
from risk import RiskManager, position_notional, floor_step
from logger import log_trade, set_log_file
from notifier import Notifier

STATE_FILE = "state.json"
LOG_FILE = "bot.log"
INTERVALO_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
}
LOG_MAX_BYTES = 5 * 1024 * 1024   # al pasarlo se rota a bot.log.1

# Campos que describen la posición abierta. Al cerrarla se reinician sólo estos:
# los contadores de riesgo tienen que sobrevivir para que los frenos funcionen.
POSITION_FIELDS = ("qty", "entry_price", "cost", "highest_price_since_buy",
                   "pending_buy", "stop_order_id", "stop_price")

# Códigos de la API que conviene reintentar (son transitorios).
REINTENTABLES = (-1021, -1003, -1015, -1001, -1016)
# La orden ya no existe: normalmente porque se ejecutó mientras la cancelábamos.
ORDEN_DESCONOCIDA = -2011


def empty_state():
    """Estado inicial: sin posición y sin frenos activos."""
    return {
        # posición
        "qty": 0.0,                  # cantidad del activo base que gestiona el bot
        "entry_price": 0.0,          # precio medio de ejecución de la compra
        "cost": 0.0,                 # USDT realmente gastados (base del PnL)
        "highest_price_since_buy": 0.0,
        "pending_buy": None,         # intención registrada antes de mandar la orden
        "stop_order_id": None,       # id del stop que está puesto en Binance
        "stop_price": 0.0,
        # control de señales
        "last_signal_candle": None,  # openTime de la última vela ya operada
        "heartbeat": None,           # marca de vida que lee monitor.py
        # riesgo
        "day": None,
        "day_pnl": 0.0,
        "day_trades": 0,
        "realized_pnl": 0.0,
        "consecutive_losses": 0,
        "peak_equity": 0.0,
        "halted": False,
        "halt_reason": "",
    }


class Bot:
    def __init__(self, log_queue=None, cfg=None):
        """`cfg` fija la configuración sin leer config.json (lo usa el simulador)."""
        self.log_queue = log_queue
        self.cfg_fija = cfg
        self.archivo_estado = STATE_FILE
        self.archivo_log = None      # None = LOG_FILE
        self.prefijo_log = ""
        self.archivo_trades = None   # None = el que tenga activo el logger
        # Tras cerrar una posición, qué vela no se puede volver a operar.
        self._cierre_pendiente = None
        self.stop_event = threading.Event()
        self.bot_thread = None

        self.client = None
        self.cfg = None
        self.strat = None
        self.riesgo = None
        self.notifier = Notifier()
        self.state = empty_state()
        self.symbol_info = {}
        self.stop_en_exchange = False  # si el exchange acepta órdenes stop

    # ------------------------------------------------------------------ utils

    def _log(self, message):
        """Envía un mensaje a la cola de la GUI si existe, si no, lo imprime.
        Siempre lo escribe además al archivo de log."""
        if self.log_queue:
            self.log_queue.put(message)
        else:
            print(f"{self.prefijo_log}{message}")
        self._a_archivo(message, self.archivo_log)

    @staticmethod
    def _a_archivo(message, ruta=None):
        """Guarda el log en disco. Sin esto, la salida de una corrida de semanas
        vive sólo en la consola: se pierde al cerrar la ventana y no hay forma de
        revisar qué pasó cuando algo falla de madrugada."""
        ruta = ruta or LOG_FILE
        try:
            if (os.path.exists(ruta)
                    and os.path.getsize(ruta) > LOG_MAX_BYTES):
                os.replace(ruta, ruta + ".1")
            marca = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
            with open(ruta, "a", encoding="utf-8") as f:
                f.write(f"{marca} {message}\n")
        except Exception:
            pass  # el logging nunca puede tumbar al bot

    def _fmt_qty(self, qty):
        return f"{qty:.{self.symbol_info['qty_precision']}f}"

    def _fmt_price(self, price):
        return f"{price:.{self.symbol_info['price_precision']}f}"

    def _floor_step(self, qty):
        return floor_step(qty, self.symbol_info['step_size'])

    def _floor_tick(self, price):
        """Trunca el precio al múltiplo de tickSize; si no, Binance rechaza la orden."""
        tick = self.symbol_info['tick_size']
        return math.floor(round(price / tick, 10)) * tick if tick > 0 else price

    def _sync_time(self):
        """Alinea el reloj con el del servidor. Sin esto Binance rechaza las
        órdenes con el error -1021 en cuanto la PC se desfasa un segundo."""
        try:
            servidor = self.client.get_server_time()['serverTime']
            self.client.timestamp_offset = servidor - int(time.time() * 1000)
            if abs(self.client.timestamp_offset) > 1000:
                self._log(f"Reloj local desfasado {self.client.timestamp_offset} ms. Corregido.")
        except Exception as e:
            self._log(f"No se pudo sincronizar el reloj: {e}")

    def _api(self, fn, *args, **kwargs):
        """Llama a un endpoint de LECTURA reintentando errores transitorios.

        No se usa para mandar órdenes: ahí un reintento a ciegas puede duplicar
        la operación. Esas se recuperan con `pending_buy`."""
        ultimo = None
        for intento in range(4):
            try:
                return fn(*args, **kwargs)
            except BinanceAPIException as e:
                if e.code == -1021:
                    self._sync_time()
                elif e.code not in REINTENTABLES and not (e.status_code or 0) >= 500:
                    raise
                ultimo = e
            except (BinanceRequestException, ConnectionError, TimeoutError, OSError) as e:
                ultimo = e
            espera = 2 ** intento
            self._log(f"Reintentando en {espera}s tras: {ultimo}")
            if self.stop_event.wait(espera):
                break
        raise ultimo

    def _free(self, asset):
        balance = self._api(self.client.get_asset_balance, asset)
        return float(balance['free']) if balance else 0.0

    def _free_locked(self, asset):
        """Libre y bloqueado. Lo que está en una orden stop cuenta como posición."""
        balance = self._api(self.client.get_asset_balance, asset)
        if not balance:
            return 0.0, 0.0
        return float(balance['free']), float(balance.get('locked', 0.0) or 0.0)

    def _get_price(self):
        return float(self._api(self.client.get_symbol_ticker,
                               symbol=self.cfg['symbol'])['price'])

    def _ejecucion(self, order):
        """Devuelve (qty, quote, fee_base, fee_quote, otros) de una orden ejecutada.

        Las órdenes market traen los `fills` en la respuesta; las stop que se
        ejecutan solas, no. En ese caso se consultan las operaciones reales."""
        base = self.symbol_info['baseAsset']
        cot = self.symbol_info['quoteAsset']
        qty = float(order.get('executedQty') or 0.0)
        quote = float(order.get('cummulativeQuoteQty') or 0.0)

        fills = order.get('fills')
        if not fills and order.get('orderId') is not None:
            try:
                fills = self._api(self.client.get_my_trades,
                                  symbol=self.cfg['symbol'],
                                  orderId=int(order['orderId']))
            except Exception as e:
                self._log(f"No se pudieron leer las comisiones de la orden: {e}")
                fills = []

        fee_base = fee_quote = 0.0
        otros = {}
        for f in fills or []:
            monto = float(f.get('commission') or 0.0)
            if monto <= 0:
                continue
            activo = f.get('commissionAsset')
            if activo == base:
                fee_base += monto
            elif activo == cot:
                fee_quote += monto
            else:
                otros[activo] = otros.get(activo, 0.0) + monto
        return qty, quote, fee_base, fee_quote, otros

    # ----------------------------------------------------------------- estado

    def _save_state(self, quiet=False):
        tmp = self.archivo_estado + ".tmp"
        with open(tmp, 'w') as f:
            json.dump(self.state, f, indent=4)
        os.replace(tmp, self.archivo_estado)  # escritura atómica: nunca deja un json a medias
        if not quiet:
            self._log(f"Estado guardado: qty={self.state['qty']} "
                      f"entry={self.state['entry_price']}")

    def _load_state(self):
        self.state = empty_state()
        if not os.path.exists(self.archivo_estado):
            return
        try:
            with open(self.archivo_estado, 'r') as f:
                raw = json.load(f)
        except (json.JSONDecodeError, IOError, OSError) as e:
            self._log(f"No se pudo leer {self.archivo_estado} ({e}). Se parte sin posición.")
            return
        if not isinstance(raw, dict):
            return
        if 'btc_balance' in raw and 'qty' not in raw:  # migración del esquema viejo
            raw['qty'] = raw.pop('btc_balance')
        self.state.update({k: v for k, v in raw.items() if k in self.state})

    def _go_flat(self):
        """Cierra la posición en el estado conservando señales y contadores de riesgo."""
        vacio = empty_state()
        for campo in POSITION_FIELDS:
            self.state[campo] = vacio[campo]

    def _bloquear_reentrada(self, candle_ts):
        """Tras un cierre, evita recomprar enseguida con la misma señal.

        Importa con estrategias de estado como Tendencia: después de un stop la
        última vela cerrada sigue diciendo "comprar". Igual que en el backtest,
        si saltó el stop no se reentra hasta que cierre la vela SIGUIENTE a la
        que está en curso; si se salió por señal, alcanza con una vela nueva."""
        if self._cierre_pendiente is None:
            return
        en_curso = self._cierre_pendiente != self.strat.nombre
        self.state['last_signal_candle'] = (
            candle_ts + INTERVALO_MS[self.cfg['interval']] if en_curso else candle_ts)
        self._cierre_pendiente = None
        self._save_state(quiet=True)

    # ------------------------------------------------------------------ setup

    def setup(self):
        """Configura el bot, carga la configuración y se conecta al cliente."""
        try:
            self._log("Cargando configuración...")
            # load_config() carga el .env por su cuenta.
            self.cfg = dict(self.cfg_fija) if self.cfg_fija else load_config()
            simulado = modo(self.cfg) == "simulado"

            problemas = validate_config(self.cfg)
            if problemas:
                self._log("Configuración inválida:")
                for p in problemas:
                    self._log(f"  - {p}")
                return False

            # Testnet y real escriben en archivos distintos: mezclar un PnL de
            # juguete con el real invalidaría el análisis y la comparación
            # contra el backtest.
            archivo = trades_file(self.cfg)
            self.archivo_estado = state_file(self.cfg)
            if simulado:
                os.makedirs(os.path.dirname(archivo), exist_ok=True)
                self.archivo_trades = archivo
            else:
                set_log_file(archivo)
            self._log(f"Registrando operaciones en {archivo}")

            self._log("Inicializando cliente de Binance...")
            if simulado:
                # Sin credenciales a propósito: no puede tocar ninguna cuenta.
                from simulador import ClienteSimulado
                self.client = ClienteSimulado(self.cfg['symbol'],
                                              self.cfg['usdt_amount'])
            else:
                clave, secreto = active_keys(self.cfg)
                self.client = Client(clave, secreto, testnet=self.cfg['testnet'])
            self._api(self.client.ping)
            self._sync_time()

            if simulado:
                self._log("Conexión OK. Modo: SIMULADO (precios reales, órdenes ficticias).")
            elif self.cfg['testnet']:
                self._log("Conexión OK. Modo: TESTNET (dinero de prueba).")
            else:
                self._log("=" * 55)
                self._log("  MODO REAL: las órdenes usan DINERO DE VERDAD.")
                self._log("=" * 55)

            self._log(f"Obteniendo reglas de trading para {self.cfg['symbol']}...")
            self.symbol_info = self._api(self.client.get_symbol_info, self.cfg['symbol'])
            if not self.symbol_info:
                self._log(f"El símbolo {self.cfg['symbol']} no existe en este mercado.")
                return False

            filtros = self.symbol_info['filters']
            lot_size = self._buscar_filtro(filtros, 'LOT_SIZE')
            price_filter = self._buscar_filtro(filtros, 'PRICE_FILTER')
            # Binance usa NOTIONAL en unos símbolos y MIN_NOTIONAL en otros.
            notional = self._buscar_filtro(filtros, 'NOTIONAL', 'MIN_NOTIONAL')

            self.symbol_info['step_size'] = float(lot_size['stepSize'])
            self.symbol_info['qty_precision'] = max(0, int(round(-math.log10(self.symbol_info['step_size']))))
            self.symbol_info['tick_size'] = float(price_filter['tickSize'])
            self.symbol_info['price_precision'] = max(0, int(round(-math.log10(self.symbol_info['tick_size']))))
            self.symbol_info['min_notional'] = float(notional['minNotional'])

            tipos = self.symbol_info.get('orderTypes', [])
            self.symbol_info['tipo_stop'] = ('STOP_LOSS' if 'STOP_LOSS' in tipos else
                                             'STOP_LOSS_LIMIT' if 'STOP_LOSS_LIMIT' in tipos
                                             else None)
            self.stop_en_exchange = bool(self.cfg.get('stop_on_exchange')
                                         and self.symbol_info['tipo_stop'])
            if self.cfg.get('stop_on_exchange') and not self.symbol_info['tipo_stop']:
                self._log("⚠️ Este símbolo no acepta órdenes stop. El stop quedará "
                          "sólo en memoria: si se cierra la app, la posición queda sin protección.")
            self._log("Reglas de trading obtenidas.")

            self.riesgo = RiskManager(self.cfg)
            self.notifier = Notifier(self.cfg, log=self._log)
            return True
        except Exception as e:
            self._log(f"Error en la configuración: {e}")
            traceback.print_exc()
            return False

    @staticmethod
    def _buscar_filtro(filtros, *tipos):
        for f in filtros:
            if f['filterType'] in tipos:
                return f
        raise KeyError(f"El símbolo no expone ninguno de los filtros {tipos}")

    # --------------------------------------------------------- reconciliación

    def _reconcile(self):
        """Contrasta state.json con lo que realmente hay en la cuenta.
        Devuelve False si no se puede verificar (en ese caso no se opera)."""
        base = self.symbol_info['baseAsset']
        try:
            precio = self._get_price()
            libre, bloqueado = self._free_locked(base)
        except Exception as e:
            self._log(f"No se pudo consultar el estado de la cuenta: {e}")
            return False

        if self.state.get('pending_buy'):
            if not self._recuperar_compra_pendiente(self.state['pending_buy']):
                return False
            libre, bloqueado = self._free_locked(base)

        # ¿El stop saltó con el bot apagado? Hay que contabilizar esa venta: sin
        # esto se tomaría como "vendida fuera del bot" y la pérdida se perdería
        # del registro y de los frenos de riesgo.
        if float(self.state.get('qty') or 0.0) > 0 and self._revisar_stop():
            libre, bloqueado = self._free_locked(base)

        # Lo que está bloqueado en una orden stop sigue siendo nuestra posición.
        total = libre + bloqueado
        qty = float(self.state.get('qty') or 0.0)
        minimo = self.symbol_info['min_notional']

        if qty > 0:
            if total >= qty - self.symbol_info['step_size']:
                self._log(f"Posición confirmada: {self._fmt_qty(qty)} {base} "
                          f"@ {self._fmt_price(self.state['entry_price'])}")
                self._adoptar_stop_existente()
            elif total * precio < minimo:
                self._log(f"⚠️ El estado registraba una posición de {self._fmt_qty(qty)} {base} "
                          f"pero la cuenta no la tiene (se vendió fuera del bot). "
                          f"Reseteando a 'sin posición'.")
                self._go_flat()
                self._cierre_pendiente = "venta_externa"
                self._save_state()
            else:
                self._log(f"⚠️ Balance real ({self._fmt_qty(total)} {base}) menor al registrado "
                          f"({self._fmt_qty(qty)}). Ajustando la posición a lo real.")
                self.state['cost'] = self.state['cost'] * (total / qty)
                self.state['qty'] = total
                self._save_state()
                self._adoptar_stop_existente()
        else:
            self._cancelar_ordenes_huerfanas()
            if total * precio >= minimo:
                self._log(f"ℹ️ Hay {self._fmt_qty(total)} {base} en la cuenta que el bot NO "
                          f"gestiona (no los compró él). Los ignora y no los va a vender.")

        if self.state.get('peak_equity', 0) <= 0:
            self.state['peak_equity'] = float(self.cfg['usdt_amount'])
        self.riesgo.rollover(self.state)

        if self.state.get('halted'):
            self._log(f"⛔ El bot está frenado por riesgo: {self.state['halt_reason']}")
            self._log("   No abrirá posiciones nuevas. Para reanudar, revisá qué pasó "
                      "y borrá 'halted' de state.json.")
        return True

    def _adoptar_stop_existente(self):
        """Busca en Binance el stop que dejamos puesto y lo vuelve a tomar."""
        if not self.stop_en_exchange:
            return
        try:
            abiertas = self._api(self.client.get_open_orders, symbol=self.cfg['symbol'])
        except Exception as e:
            self._log(f"No se pudieron leer las órdenes abiertas: {e}")
            return
        stops = [o for o in abiertas
                 if o.get('side') == 'SELL' and 'STOP' in (o.get('type') or '')]
        if not stops:
            self.state['stop_order_id'] = None
            self.state['stop_price'] = 0.0
            self._log("No hay stop puesto en el exchange; se colocará uno.")
            return
        orden = stops[0]
        self.state['stop_order_id'] = orden['orderId']
        self.state['stop_price'] = float(orden.get('stopPrice') or 0.0)
        self._save_state(quiet=True)
        self._log(f"Stop recuperado del exchange @ {self._fmt_price(self.state['stop_price'])}")
        for extra in stops[1:]:
            self._cancelar_orden(extra['orderId'], "stop duplicado")

    def _cancelar_ordenes_huerfanas(self):
        """Sin posición no debería quedar ningún stop nuestro colgado."""
        if not self.stop_en_exchange:
            return
        try:
            abiertas = self._api(self.client.get_open_orders, symbol=self.cfg['symbol'])
        except Exception:
            return
        for o in abiertas:
            if o.get('side') == 'SELL' and 'STOP' in (o.get('type') or ''):
                self._log("Cancelando un stop que quedó colgado sin posición.")
                self._cancelar_orden(o['orderId'], "sin posición")

    def _recuperar_compra_pendiente(self, pending):
        """El proceso murió entre mandar la compra y guardar el estado.
        Le preguntamos a Binance qué pasó realmente."""
        base = self.symbol_info['baseAsset']
        self._log("⚠️ Hay una compra pendiente de una sesión anterior. Verificando con Binance...")
        try:
            trades = self._api(self.client.get_my_trades, symbol=self.cfg['symbol'],
                               startTime=int(pending['ts']) - 5000)
        except Exception as e:
            self._log(f"No se pudo verificar la compra pendiente: {e}. "
                      f"El bot no operará hasta poder confirmarla.")
            return False

        compras = [t for t in trades if t.get('isBuyer')]
        if not compras:
            self._log("La orden nunca llegó a ejecutarse. Se continúa sin posición.")
            self.state['pending_buy'] = None
            self._save_state()
            return True

        qty = sum(float(t['qty']) for t in compras)
        cost = sum(float(t['quoteQty']) for t in compras)
        fee = sum(float(t['commission']) for t in compras if t['commissionAsset'] == base)
        neto = qty - fee
        entrada = cost / qty if qty else 0.0

        self.state['qty'] = neto
        self.state['cost'] = cost
        self.state['entry_price'] = entrada
        self.state['highest_price_since_buy'] = max(
            float(self.state.get('highest_price_since_buy') or 0.0), entrada)
        self.state['pending_buy'] = None
        self._save_state()
        self._log(f"✅ Posición recuperada desde el historial: {self._fmt_qty(neto)} {base} "
                  f"@ {self._fmt_price(entrada)}")
        return True

    # ------------------------------------------------------------------ velas

    def _velas_cerradas(self):
        """Devuelve (closes, openTime_última_cerrada) usando SOLO velas cerradas.
        La última que devuelve Binance es la vela en curso: sus valores todavía se
        mueven, así que operar con ella genera señales que después desaparecen."""
        limite = min(1000, max(self.strat.min_candles + 5, 100))
        klines = self._api(self.client.get_klines, symbol=self.cfg['symbol'],
                           interval=self.cfg['interval'], limit=limite)
        if len(klines) < 2:
            return [], None
        cerradas = klines[:-1]
        return [float(k[4]) for k in cerradas], int(cerradas[-1][0])

    # ------------------------------------------------------- stop en Binance

    def _precio_stop(self):
        return self._floor_tick(self.state['highest_price_since_buy']
                                * (1 - self.cfg['trailing_stop']))

    def _colocar_stop(self, precio_actual):
        """Deja el stop puesto en Binance, para que proteja aunque la app se cierre."""
        if not self.stop_en_exchange:
            return False

        base = self.symbol_info['baseAsset']
        disparo = self._precio_stop()
        if disparo <= 0 or disparo >= precio_actual:
            # El precio ya está por debajo del stop: no hay nada que programar,
            # hay que salir ahora.
            return False

        libre = self._free(base)
        qty = self._floor_step(min(float(self.state['qty']), libre))
        if qty <= 0 or qty * precio_actual < self.symbol_info['min_notional']:
            return False

        params = dict(symbol=self.cfg['symbol'], side='SELL',
                      quantity=self._fmt_qty(qty),
                      stopPrice=self._fmt_price(disparo))
        tipo = self.symbol_info['tipo_stop']
        if tipo == 'STOP_LOSS_LIMIT':
            limite = self._floor_tick(disparo * (1 - self.cfg['stop_limit_offset']))
            params.update(type='STOP_LOSS_LIMIT', timeInForce='GTC',
                          price=self._fmt_price(limite))
        else:
            params.update(type='STOP_LOSS')

        try:
            orden = self.client.create_order(**params)
        except BinanceAPIException as e:
            self._log(f"⚠️ No se pudo colocar el stop en Binance [{e.code}]: {e.message}. "
                      f"Se vigilará el stop desde la app mientras tanto.")
            return False

        self.state['stop_order_id'] = orden['orderId']
        self.state['stop_price'] = disparo
        self._save_state(quiet=True)
        self._log(f"🛡️ Stop colocado en Binance @ {self._fmt_price(disparo)} "
                  f"({self._fmt_qty(qty)} {base}). Protege aunque cierres la app.")
        return True

    def _cancelar_orden(self, order_id, motivo=""):
        """Cancela una orden. Devuelve 'cancelada', 'ejecutada' o 'error'."""
        try:
            self.client.cancel_order(symbol=self.cfg['symbol'], orderId=order_id)
            return 'cancelada'
        except BinanceAPIException as e:
            if e.code == ORDEN_DESCONOCIDA:
                # Se ejecutó (o ya no existe) entre que la miramos y la cancelamos.
                return 'ejecutada'
            self._log(f"No se pudo cancelar la orden {order_id} ({motivo}): {e.message}")
            return 'error'
        except Exception as e:
            self._log(f"No se pudo cancelar la orden {order_id} ({motivo}): {e}")
            return 'error'

    def _revisar_stop(self):
        """Mira si el stop puesto en Binance se ejecutó. Devuelve True si cerró
        la posición."""
        order_id = self.state.get('stop_order_id')
        if not order_id:
            return False
        try:
            orden = self._api(self.client.get_order, symbol=self.cfg['symbol'],
                              orderId=order_id)
        except Exception as e:
            self._log(f"No se pudo consultar el stop: {e}")
            return False

        estado = orden.get('status')
        if estado == 'FILLED':
            self._log("🔴 El stop se ejecutó en Binance.")
            self._registrar_venta(orden, "trailing_stop")
            return True
        if estado == 'PARTIALLY_FILLED':
            self._log("El stop se ejecutó parcialmente. Cancelando el resto y saliendo.")
            self._cancelar_orden(order_id, "stop parcial")
            self.state['stop_order_id'] = None
            self._registrar_venta(orden, "trailing_stop_parcial", cerrar=False)
            self._vender_a_mercado("resto_tras_stop_parcial")
            return True
        if estado in ('CANCELED', 'EXPIRED', 'REJECTED'):
            self._log(f"El stop ya no está activo ({estado}). Se colocará uno nuevo.")
            self.state['stop_order_id'] = None
            self.state['stop_price'] = 0.0
            self._save_state(quiet=True)
        return False

    def _trail_stop(self, precio):
        """Sube el stop cuando el precio hace un máximo nuevo."""
        if not self.stop_en_exchange:
            return
        nuevo = self._precio_stop()
        actual = float(self.state.get('stop_price') or 0.0)
        if not self.state.get('stop_order_id'):
            self._colocar_stop(precio)
            return
        # Sólo se mueve si sube al menos un tick: si no, se gastan llamadas a la
        # API cancelando y recolocando por diferencias irrelevantes.
        if nuevo <= actual + self.symbol_info['tick_size'] / 2:
            return

        # Un stop de venta tiene que quedar POR DEBAJO del precio actual o
        # Binance lo rechaza (se dispararía al instante). Se comprueba ANTES de
        # cancelar: cancelar primero y descubrir después que el nuevo no entra
        # deja la posición sin ninguna protección.
        if nuevo >= precio:
            self._log(f"No se sube el stop a {self._fmt_price(nuevo)}: quedaría por encima "
                      f"del precio ({self._fmt_price(precio)}). Se mantiene el actual.")
            return

        resultado = self._cancelar_orden(self.state['stop_order_id'], "subir el trailing")
        if resultado == 'ejecutada':
            return  # el próximo ciclo lo detecta como FILLED
        if resultado == 'error':
            return
        self.state['stop_order_id'] = None
        self._log(f"Subiendo el stop de {self._fmt_price(actual)} a {self._fmt_price(nuevo)}")

        if self._colocar_stop(precio):
            return

        # El viejo ya no está y el nuevo no entró: la posición quedó desprotegida.
        # El próximo ciclo vuelve a intentar colocarlo, pero hay que avisar ya.
        self.state['stop_price'] = 0.0
        self._save_state(quiet=True)
        self._log("⚠️ Se canceló el stop anterior y no se pudo colocar el nuevo. "
                  "La posición está SIN protección hasta el próximo ciclo.")
        self.notifier.send(
            f"{self.cfg['symbol']}: se canceló el stop y no se pudo recolocar. "
            f"La posición está SIN protección en el exchange.",
            clave="sin_stop", nivel="alert", cooldown=600)

    # ------------------------------------------------------------ operaciones

    def _capital(self):
        """Capital de referencia para dimensionar: lo asignado más lo ganado."""
        return max(0.0, float(self.cfg['usdt_amount']) + float(self.state.get('realized_pnl', 0.0)))

    def _intentar_compra(self, closes, candle_ts, precio, quote_libre):
        ultima = self.state.get('last_signal_candle')
        if ultima is not None and candle_ts <= ultima:
            return  # esta vela ya se evaluó y se operó, o está bloqueada
        if not self.strat.should_buy(closes):
            return

        base = self.symbol_info['baseAsset']
        quote = self.symbol_info['quoteAsset']
        self._log("Señal de compra detectada en vela cerrada.")
        self.state['last_signal_candle'] = candle_ts

        puede, motivo = self.riesgo.can_open(self.state)
        if not puede:
            self._log(f"⛔ Señal ignorada por gestión de riesgo: {motivo}")
            self._save_state(quiet=True)
            return

        capital = self._capital()
        nominal = position_notional(self.cfg['sizing_mode'], capital,
                                    float(self.cfg['risk']),
                                    float(self.cfg['trailing_stop']),
                                    float(self.cfg['max_position_pct']))
        nominal = min(nominal, quote_libre)
        if nominal <= 0:
            self._log("El dimensionado dio una posición de cero.")
            self._save_state(quiet=True)
            return

        qty = self._floor_step(nominal / precio)
        if qty * precio < self.symbol_info['min_notional']:
            self._log(f"Valor nocional ({qty * precio:.2f}) menor que el mínimo "
                      f"({self.symbol_info['min_notional']}). "
                      f"Disponible: {quote_libre:.2f} {quote}.")
            self._save_state(quiet=True)
            return

        # Registrar la INTENCIÓN antes de mandar la orden: si el proceso muere
        # justo después, _recuperar_compra_pendiente() puede reconstruirla.
        self.state['pending_buy'] = {"ts": int(time.time() * 1000), "qty": qty}
        self._save_state(quiet=True)

        self._log(f"Colocando compra por {qty * precio:.2f} {quote}...")
        order = self.client.order_market_buy(symbol=self.cfg['symbol'],
                                             quantity=self._fmt_qty(qty))

        ejecutado, cost, fee_base, _, otros = self._ejecucion(order)
        if ejecutado <= 0:
            self._log("La orden no se ejecutó.")
            self.state['pending_buy'] = None
            self._save_state(quiet=True)
            return

        # La comisión de una compra market se cobra EN EL ACTIVO BASE: recibimos
        # menos BTC de los que dice executedQty. Vender executedQty entero falla.
        neto = ejecutado - fee_base
        entrada = cost / ejecutado

        self.state.update({
            "qty": neto,
            "cost": cost,
            "entry_price": entrada,
            "highest_price_since_buy": entrada,
            "pending_buy": None,
        })
        self._save_state(quiet=True)

        self._log(f"🔔 BUY {self._fmt_qty(neto)} {base} @ {self._fmt_price(entrada)} {quote} "
                  f"(comisión {fee_base:.8f} {base})")
        if otros:
            self._log(f"   Nota: parte de la comisión se cobró en {otros}; "
                      f"ese costo no queda reflejado en el PnL en {quote}.")
        log_trade(action="BUY", symbol=self.cfg['symbol'], price=entrada,
                  quantity=neto, cost=cost, fee=fee_base, fee_asset=base,
                  reason=self.strat.nombre, ruta=self.archivo_trades)

        self.notifier.send(
            f"COMPRA {self.cfg['symbol']}\n"
            f"{self._fmt_qty(neto)} {base} @ {self._fmt_price(entrada)} {quote}\n"
            f"Invertido: {cost:.2f} {quote}", nivel="info")

        if not self._colocar_stop(precio):
            self._log("⚠️ La posición quedó SIN stop en el exchange: sólo protegida "
                      "mientras el bot esté corriendo.")
            self.notifier.send(
                f"La posición de {self.cfg['symbol']} quedó SIN stop en el exchange. "
                f"Sólo está protegida mientras el bot siga corriendo.",
                clave="sin_stop", nivel="alert", cooldown=1800)

    def _gestionar_posicion(self, precio, closes):
        # 1) ¿El stop de Binance ya se ejecutó?
        if self._revisar_stop():
            return

        # 2) Actualizar el máximo alcanzado.
        if precio > self.state['highest_price_since_buy']:
            self.state['highest_price_since_buy'] = precio
            self._save_state(quiet=True)

        stop = self._precio_stop()
        entrada = self.state['entry_price']
        self._log(f"Máximo: {self._fmt_price(self.state['highest_price_since_buy'])} | "
                  f"Stop: {self._fmt_price(stop)} | "
                  f"PnL abierto: {(precio - entrada) * self.state['qty']:+.2f}")

        # 3) Salidas discrecionales que no cubre el stop.
        tp = float(self.cfg.get('take_profit') or 0.0)
        if tp > 0 and precio >= entrada * (1 + tp):
            self._log(f"🎯 Objetivo de +{tp * 100:.1f}% alcanzado. Vendiendo...")
            self._vender_a_mercado("take_profit")
            return

        if ((self.cfg.get('exit_on_cross') or self.strat.sale_por_senal)
                and self.strat.should_sell(closes)):
            self._log("📉 Señal de salida de la estrategia. Vendiendo...")
            self._vender_a_mercado(self.strat.nombre)
            return

        # 4) Stop.
        if self.stop_en_exchange and self.state.get('stop_order_id'):
            self._trail_stop(precio)
        elif precio < stop:
            # Sin stop en el exchange, lo vigila la app.
            self._log("🔴 Trailing Stop activado. Vendiendo...")
            self._vender_a_mercado("trailing_stop")
        else:
            self._colocar_stop(precio)

    def _vender_a_mercado(self, motivo):
        """Cierra la posición a mercado, cancelando antes el stop si lo hubiera."""
        base = self.symbol_info['baseAsset']

        if self.state.get('stop_order_id'):
            resultado = self._cancelar_orden(self.state['stop_order_id'], "salida a mercado")
            if resultado == 'ejecutada':
                self._log("El stop se ejecutó justo antes de la venta manual.")
                if self._revisar_stop():
                    return
            self.state['stop_order_id'] = None
            self.state['stop_price'] = 0.0
            self._save_state(quiet=True)

        registrado = float(self.state['qty'])
        libre = self._free(base)
        precio = self._get_price()
        qty = self._floor_step(min(registrado, libre))

        if qty <= 0 or qty * precio < self.symbol_info['min_notional']:
            self._log(f"⚠️ No queda cantidad vendible ({self._fmt_qty(qty)} {base}, nocional "
                      f"{qty * precio:.2f} < {self.symbol_info['min_notional']}). Se cierra la "
                      f"posición en el estado para no bloquear el bot; ese resto queda como polvo.")
            self._go_flat()
            self._cierre_pendiente = motivo
            self._save_state()
            return

        order = self.client.order_market_sell(symbol=self.cfg['symbol'],
                                              quantity=self._fmt_qty(qty))
        self._registrar_venta(order, motivo)

    def _registrar_venta(self, order, motivo, cerrar=True):
        """Contabiliza una venta ejecutada (a mercado o por stop) y aplica riesgo."""
        base = self.symbol_info['baseAsset']
        quote = self.symbol_info['quoteAsset']
        registrado = float(self.state['qty'])

        vendido, bruto, fee_base, fee_quote, otros = self._ejecucion(order)
        if vendido <= 0:
            self._log("La orden de venta no se ejecutó. Se reintentará en el próximo ciclo.")
            return

        neto = bruto - fee_quote
        base_costo = self.state['cost'] * (vendido / registrado) if registrado else 0.0
        pnl = neto - base_costo
        # Comisión total de la operación, expresada en USDT.
        precio_medio = bruto / vendido
        comision_total = fee_quote + fee_base * precio_medio

        self._log(f"🔔 SELL {self._fmt_qty(vendido)} {base} @ "
                  f"{self._fmt_price(precio_medio)} {quote}  [{motivo}]")
        self._log(f"   Ingreso neto: {neto:.2f} | Costo: {base_costo:.2f} | "
                  f"PnL real (comisiones incluidas): {pnl:+.2f} {quote}")
        if otros:
            self._log(f"   Nota: parte de la comisión se cobró en {otros}; "
                      f"ese costo no queda reflejado en el PnL.")

        log_trade(action="SELL", symbol=self.cfg['symbol'], price=precio_medio,
                  quantity=vendido, revenue=neto, pnl=pnl,
                  fee=comision_total, fee_asset=quote, reason=motivo,
                  ruta=self.archivo_trades)

        frenado = self.riesgo.register_trade(self.state, pnl)

        if cerrar:
            self._go_flat()
            self._cierre_pendiente = motivo
        else:
            self.state['qty'] = max(0.0, registrado - vendido)
            self.state['cost'] = max(0.0, self.state['cost'] - base_costo)
        self._save_state()

        self.notifier.send(
            f"VENTA {self.cfg['symbol']}  [{motivo}]\n"
            f"{self._fmt_qty(vendido)} {base} @ {self._fmt_price(precio_medio)} {quote}\n"
            f"PnL: {pnl:+.2f} {quote}  (comisiones incluidas)",
            nivel="ok" if pnl > 0 else "warn")

        if frenado:
            self._log("=" * 55)
            self._log(f"⛔ BOT FRENADO POR RIESGO: {frenado}")
            self._log("=" * 55)
            self.notifier.send(
                f"BOT FRENADO POR RIESGO\n{frenado}\n"
                f"No abrirá posiciones nuevas hasta que lo reanudes.",
                clave="frenado", nivel="alert", cooldown=3600)

    # ------------------------------------------------------------------- loop

    def run(self):
        """El bucle principal del bot."""
        if not self.setup():
            self._log("Finalizando el bot debido a un error en la configuración.")
            return

        try:
            self.strat = desde_config(self.cfg)
        except ValueError as e:
            self._log(f"Finalizando el bot: {e}")
            return

        self._load_state()

        if not self._reconcile():
            self._log("Finalizando el bot: no se pudo verificar el estado de la cuenta.")
            return

        base = self.symbol_info['baseAsset']
        quote = self.symbol_info['quoteAsset']
        espera = int(self.cfg.get('poll_seconds', 60))

        self._log(f"🚀 Bot iniciado para {self.cfg['symbol']}")
        self._log(f"   Capital: {self.cfg['usdt_amount']:.2f} {quote} | "
                  f"Dimensionado: {self.cfg['sizing_mode']} ({self.cfg['risk'] * 100:.1f}%) | "
                  f"Trailing: {self.cfg['trailing_stop'] * 100:.1f}%")
        self._log(f"   Stop en el exchange: {'sí' if self.stop_en_exchange else 'NO'} | "
                  f"Pérdida diaria máx: {self.cfg['max_daily_loss_pct'] * 100:.1f}% | "
                  f"Drawdown máx: {self.cfg['max_drawdown_pct'] * 100:.1f}%")

        self.notifier.send(
            f"Bot iniciado: {self.cfg['symbol']} {self.cfg['interval']} "
            f"({modo(self.cfg).upper()})", nivel="ok")

        while not self.stop_event.is_set():
            try:
                self._log(f"\nLoop a las {time.strftime('%H:%M:%S')}")
                self.riesgo.rollover(self.state)
                # Marca de vida para monitor.py: sin esto no hay forma de
                # distinguir 'el bot está tranquilo' de 'el bot está muerto'.
                self.state['heartbeat'] = time.time()
                self._save_state(quiet=True)

                precio = self._get_price()
                closes, candle_ts = self._velas_cerradas()
                if candle_ts is None:
                    self._log("No hay suficientes velas cerradas todavía.")
                    self.stop_event.wait(espera)
                    continue

                qty = float(self.state.get('qty') or 0.0)
                quote_libre = self._free(quote)
                self._log(f"{quote}: {quote_libre:.2f} | {base}: {self._fmt_qty(qty)} | "
                          f"Precio: {self._fmt_price(precio)}")

                self._bloquear_reentrada(candle_ts)  # cierres vistos al arrancar
                if qty <= 0:
                    self._intentar_compra(closes, candle_ts, precio, quote_libre)
                else:
                    self._gestionar_posicion(precio, closes)
                    self._bloquear_reentrada(candle_ts)

            except BinanceAPIException as e:
                self._log(f"⚠️ Error de la API de Binance [{e.code}]: {e.message}")
            except Exception as e:
                self._log(f"⚠️ Error en bucle principal: {e}")
                traceback.print_exc()

            self.stop_event.wait(espera)

        self._log("Bucle del bot detenido.")
        self.notifier.send(f"Bot detenido: {self.cfg['symbol']}", nivel="info")

    def start(self):
        """Inicia el bot en un hilo separado."""
        self.stop_event.clear()
        self.bot_thread = threading.Thread(target=self.run, daemon=True)
        self.bot_thread.start()
        self._log("Hilo del bot iniciado.")

    def stop(self):
        """Pide al bucle que termine.

        El evento se activa SIEMPRE, aunque el hilo no lo haya creado start():
        antes esto estaba dentro del `if`, así que si alguien corría el bot en
        un hilo propio la señal nunca llegaba y el bucle no paraba nunca.
        Activarlo de más es inofensivo; de menos deja el bot colgado."""
        self.stop_event.set()
        if self.bot_thread and self.bot_thread.is_alive():
            self._log("Señal de detención enviada al bot.")



def _configurar_consola():
    """En Windows la consola suele ser cp1252 y revienta al imprimir los emojis
    del log (UnicodeEncodeError). Forzamos UTF-8 con reemplazo."""
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

if __name__ == '__main__':
    _configurar_consola()
    bot = Bot()
    bot.run()
