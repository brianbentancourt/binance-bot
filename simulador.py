# simulador.py
"""Simulación con precios REALES y órdenes ficticias.

La testnet sirve para probar que las órdenes funcionan, pero sus precios tienen
picos falsos que disparan stops que en el mercado real no se habrían tocado: su
PnL no dice nada de la estrategia. Acá los precios salen del mercado real de
Binance (endpoints públicos, sin claves) y las órdenes se ejecutan en una cuenta
inventada que vive en `simulacion/`.

El bot que corre es el mismo de main.py: sólo cambia el cliente. Este módulo no
lee ni recibe credenciales, así que no puede operar en ninguna cuenta.

Uso:
    python simulador.py                       BTC y ETH, 1000 USDT ficticios cada uno
    python simulador.py --informe             cómo viene, contra comprar y mantener
    python simulador.py --simbolos BTCUSDT --capital 500
"""
import argparse
import json
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone

from binance.client import Client
from binance.exceptions import BinanceAPIException

CARPETA = "simulacion"
MINUTO = 60_000
# Puerto local que se ocupa mientras corre: evita dos simuladores a la vez
# pisándose los mismos archivos.
PUERTO_CANDADO = 47653


def ruta_cuenta(symbol):
    return os.path.join(CARPETA, f"cuenta_{symbol}.json")


def _error(codigo, mensaje):
    """Mismo tipo de error que devuelve Binance, para que el bot lo trate igual."""
    return BinanceAPIException(None, 400, json.dumps({"code": codigo, "msg": mensaje}))


class ClienteSimulado:
    """Imita la parte del cliente de Binance que usa el bot.

    Cobra comisión y deslizamiento en las dos puntas, con los mismos valores por
    defecto que el backtester, para que los resultados sean comparables."""

    def __init__(self, symbol, capital, fee_rate=0.001, slippage=0.0005,
                 publico=None, reloj=time.time):
        self.symbol = symbol
        self.fee_rate, self.slippage = fee_rate, slippage
        # Cliente sin claves: sólo puede leer datos públicos.
        self.publico = publico if publico is not None else Client()
        self.reloj = reloj
        self.timestamp_offset = 0
        info = self.publico.get_symbol_info(symbol)
        if not info:
            raise ValueError(f"El símbolo {symbol} no existe.")
        self.base, self.quote = info["baseAsset"], info["quoteAsset"]
        self.cuenta = self._cargar(float(capital))

    # ------------------------------------------------------------- persistencia

    def _cargar(self, capital):
        ruta = ruta_cuenta(self.symbol)
        if os.path.exists(ruta):
            # Si está dañada, que falle: empezar de cero en silencio borraría
            # el historial de la simulación.
            with open(ruta, encoding="utf-8") as f:
                return json.load(f)
        cuenta = {
            "symbol": self.symbol, "capital": capital,
            "inicio": self._ahora(), "precio_inicio": self._precio(),
            "saldos": {self.base: 0.0, self.quote: capital},
            "siguiente_id": 1, "ordenes": {}, "operaciones": [],
        }
        self._guardar(cuenta)
        return cuenta

    def _guardar(self, cuenta=None):
        ruta = ruta_cuenta(self.symbol)
        os.makedirs(CARPETA, exist_ok=True)
        tmp = ruta + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cuenta if cuenta is not None else self.cuenta, f, indent=2)
        os.replace(tmp, ruta)

    # ----------------------------------------------------------- datos públicos

    def _ahora(self):
        return int(self.reloj() * 1000) + self.timestamp_offset

    def _precio(self):
        return float(self.publico.get_symbol_ticker(symbol=self.symbol)["price"])

    def ping(self):
        return self.publico.ping()

    def get_server_time(self):
        return self.publico.get_server_time()

    def get_symbol_info(self, symbol):
        return self.publico.get_symbol_info(symbol)

    def get_klines(self, **kw):
        return self.publico.get_klines(**kw)

    def get_symbol_ticker(self, symbol):
        return self.publico.get_symbol_ticker(symbol=symbol)

    # ------------------------------------------------------------------- cuenta

    def _abiertas(self):
        return [o for o in self.cuenta["ordenes"].values() if o["status"] == "NEW"]

    def get_asset_balance(self, asset):
        self._revisar_stops()
        total = self.cuenta["saldos"].get(asset, 0.0)
        bloqueado = (sum(o["cantidad"] for o in self._abiertas())
                     if asset == self.base else 0.0)
        return {"asset": asset, "free": repr(max(0.0, total - bloqueado)),
                "locked": repr(bloqueado)}

    def get_open_orders(self, symbol):
        self._revisar_stops()
        return [dict(o) for o in self._abiertas()]

    def get_order(self, symbol, orderId):
        self._revisar_stops()
        orden = self.cuenta["ordenes"].get(str(orderId))
        if orden is None:
            raise _error(-2013, "Order does not exist.")
        return dict(orden)

    def get_my_trades(self, symbol, orderId=None, startTime=None):
        return [dict(t) for t in self.cuenta["operaciones"]
                if (orderId is None or t["orderId"] == int(orderId))
                and (startTime is None or t["time"] >= int(startTime))]

    # ------------------------------------------------------------------ órdenes

    def _nueva_orden(self, **campos):
        oid = self.cuenta["siguiente_id"]
        self.cuenta["siguiente_id"] = oid + 1
        orden = {"orderId": oid, "symbol": self.symbol, "executedQty": "0",
                 "cummulativeQuoteQty": "0", **campos}
        self.cuenta["ordenes"][str(oid)] = orden
        return orden

    def _ejecutar(self, orden, cantidad, precio, momento):
        """Mueve los saldos. Compra: comisión en el activo base. Venta: en USDT."""
        compra = orden["side"] == "BUY"
        importe = cantidad * precio
        saldos = self.cuenta["saldos"]
        if compra:
            comision, activo = cantidad * self.fee_rate, self.base
            saldos[self.quote] -= importe
            saldos[self.base] += cantidad - comision
        else:
            comision, activo = importe * self.fee_rate, self.quote
            saldos[self.base] = max(0.0, saldos[self.base] - cantidad)
            saldos[self.quote] += importe - comision
        operacion = {"orderId": orden["orderId"], "isBuyer": compra, "time": momento,
                     "price": repr(precio), "qty": repr(cantidad),
                     "quoteQty": repr(importe), "commission": repr(comision),
                     "commissionAsset": activo}
        self.cuenta["operaciones"].append(operacion)
        orden.update(status="FILLED", executedQty=repr(cantidad),
                     cummulativeQuoteQty=repr(importe), fills=[operacion])
        self._guardar()
        return dict(orden)

    def order_market_buy(self, symbol, quantity):
        cantidad = float(quantity)
        precio = self._precio() * (1 + self.slippage)
        if cantidad <= 0 or cantidad * precio > self.cuenta["saldos"][self.quote]:
            raise _error(-2010, "Account has insufficient balance for requested action.")
        orden = self._nueva_orden(side="BUY", type="MARKET")
        return self._ejecutar(orden, cantidad, precio, self._ahora())

    def order_market_sell(self, symbol, quantity):
        cantidad = float(quantity)
        if cantidad <= 0 or cantidad > float(self.get_asset_balance(self.base)["free"]) + 1e-12:
            raise _error(-2010, "Account has insufficient balance for requested action.")
        precio = self._precio() * (1 - self.slippage)
        orden = self._nueva_orden(side="SELL", type="MARKET")
        return self._ejecutar(orden, cantidad, precio, self._ahora())

    def create_order(self, symbol, side, type, quantity, stopPrice, **_):
        """Sólo stops de venta, que es lo único que el bot manda por acá."""
        if side != "SELL" or "STOP" not in type:
            raise _error(-1116, "Invalid orderType.")
        cantidad, disparo = float(quantity), float(stopPrice)
        if cantidad > float(self.get_asset_balance(self.base)["free"]) + 1e-12:
            raise _error(-2010, "Account has insufficient balance for requested action.")
        if disparo >= self._precio():
            raise _error(-2010, "Stop price would trigger immediately.")
        # Se vigila desde el próximo minuto entero: el minuto en curso incluye
        # precios ANTERIORES a la orden, que no pueden dispararla.
        desde = (self._ahora() // MINUTO + 1) * MINUTO
        orden = self._nueva_orden(side=side, type=type, status="NEW", cantidad=cantidad,
                                  stopPrice=repr(disparo), revisado=desde)
        self._guardar()
        return dict(orden)

    def cancel_order(self, symbol, orderId):
        self._revisar_stops()
        orden = self.cuenta["ordenes"].get(str(orderId))
        if orden is None or orden["status"] != "NEW":
            raise _error(-2011, "Unknown order sent.")
        orden["status"] = "CANCELED"
        self._guardar()
        return dict(orden)

    def _revisar_stops(self):
        """Dispara los stops mirando las velas REALES de 1 minuto.

        Recorre todo lo transcurrido desde la última revisión: si la PC estuvo
        apagada y el precio tocó el stop, se ejecuta igual, como en Binance."""
        for orden in self._abiertas():
            disparo, ahora = float(orden["stopPrice"]), self._ahora()
            previo = orden["revisado"]
            while orden["status"] == "NEW" and orden["revisado"] + MINUTO <= ahora:
                velas = [v for v in self.publico.get_klines(
                    symbol=self.symbol, interval="1m",
                    startTime=orden["revisado"], limit=1000)
                    if int(v[0]) + MINUTO <= ahora]
                if not velas:
                    break
                for v in velas:
                    if float(v[3]) <= disparo:
                        # Si abrió por debajo hubo un hueco: sale a la apertura.
                        precio = min(float(v[1]), disparo) * (1 - self.slippage)
                        self._ejecutar(orden, orden["cantidad"], precio,
                                       int(v[0]) + MINUTO - 1)
                        break
                orden["revisado"] = int(velas[-1][0]) + MINUTO
            if orden["status"] == "NEW" and orden["revisado"] != previo:
                self._guardar()


# ------------------------------------------------------------------- informe

def resumen(cuenta, precio, fee_rate=0.001, slippage=0.0005):
    """Capital actual de la simulación contra haber comprado y mantenido."""
    quote = next(a for a in cuenta["saldos"] if cuenta["symbol"].endswith(a))
    base = next(a for a in cuenta["saldos"] if a != quote)
    cantidad = cuenta["saldos"][base]
    # Lo abierto se valúa como si se vendiera ahora, con sus costos.
    capital = cuenta["saldos"][quote] + cantidad * precio * (1 - slippage) * (1 - fee_rate)
    costo = (1 - fee_rate) ** 2 * (1 - slippage) / (1 + slippage)
    mantener = cuenta["capital"] * precio / cuenta["precio_inicio"] * costo
    ventas = sum(1 for t in cuenta["operaciones"] if not t["isBuyer"])
    return {"capital": capital, "retorno": capital / cuenta["capital"] - 1,
            "mantener": mantener, "retorno_mantener": mantener / cuenta["capital"] - 1,
            "comprado": cantidad * precio >= 1.0, "cerradas": ventas}


def informe(simbolos):
    publico = Client()
    for s in simbolos:
        ruta = ruta_cuenta(s)
        if not os.path.exists(ruta):
            print(f"{s}: todavía no se simuló.")
            continue
        with open(ruta, encoding="utf-8") as f:
            cuenta = json.load(f)
        precio = float(publico.get_symbol_ticker(symbol=s)["price"])
        r = resumen(cuenta, precio)
        inicio = datetime.fromtimestamp(cuenta["inicio"] / 1000, tz=timezone.utc)
        dias = (time.time() * 1000 - cuenta["inicio"]) / 86_400_000
        print(f"\n{s}  desde {inicio:%Y-%m-%d} ({dias:.1f} días)  "
              f"{'COMPRADO' if r['comprado'] else 'en USDT'}  "
              f"operaciones cerradas: {r['cerradas']}")
        print(f"  Estrategia         : {r['capital']:9.2f} USDT ({r['retorno']:+.2%})")
        print(f"  Comprar y mantener : {r['mantener']:9.2f} USDT ({r['retorno_mantener']:+.2%})")
    print("\nEsta estrategia opera muy poco (unas 6 veces por año y par): unos meses\n"
          "validan que el bot ejecute bien, no alcanzan para probar que gana.")


# ----------------------------------------------------------------- ejecución

def crear_bot(symbol, capital, alertas=True):
    from config import config_simulacion, load_config
    from main import Bot

    if os.path.exists(ruta_cuenta(symbol)):
        with open(ruta_cuenta(symbol), encoding="utf-8") as f:
            previo = float(json.load(f)["capital"])
        if previo != capital:
            print(f"{symbol}: ya hay una simulación con {previo:.2f} USDT; se continúa ésa.")
        capital = previo
    cfg = config_simulacion(load_config(), symbol, capital)
    if not alertas:
        cfg["notify_enabled"] = False
    os.makedirs(CARPETA, exist_ok=True)
    bot = Bot(cfg=cfg)
    bot.archivo_log = os.path.join(CARPETA, f"bot_{symbol}.log")
    bot.prefijo_log = f"[{symbol}] "
    return bot


def correr(simbolos, capital, alertas=True, parar=None, reintento=60):
    """Un hilo por par. Si uno se cae (p. ej. arrancó sin internet), se relanza."""
    parar = parar or threading.Event()
    bots, hilos, caido = {}, {}, {}
    try:
        while not parar.is_set():
            for s in simbolos:
                if s in hilos and hilos[s].is_alive():
                    continue
                if s in hilos and s not in caido:
                    caido[s] = time.time()
                    print(f"[{s}] El bot se detuvo. Se reintenta en {reintento}s.")
                if s in caido and time.time() - caido[s] < reintento:
                    continue
                caido.pop(s, None)
                bots[s] = crear_bot(s, capital, alertas)
                hilos[s] = threading.Thread(target=bots[s].run, name=s, daemon=True)
                hilos[s].start()
            parar.wait(1)
    except KeyboardInterrupt:
        print("\nDeteniendo la simulación...")
    finally:
        for b in bots.values():
            b.stop()
        for h in hilos.values():
            h.join(timeout=30)


def main(argv=None):
    p = argparse.ArgumentParser(description="Simulación con precios reales")
    p.add_argument("--simbolos", nargs="+", default=["BTCUSDT", "ETHUSDT"])
    p.add_argument("--capital", type=float, default=1000.0,
                   help="USDT ficticios por par (sólo al empezar)")
    p.add_argument("--informe", action="store_true", help="mostrar resultados y salir")
    p.add_argument("--sin-alertas", action="store_true", help="no mandar a Telegram")
    args = p.parse_args(argv)
    simbolos = list(dict.fromkeys(s.upper() for s in args.simbolos))

    if args.informe:
        informe(simbolos)
        return 0
    if args.capital <= 0:
        p.error("--capital debe ser mayor que cero")

    candado = socket.socket()
    try:
        candado.bind(("127.0.0.1", PUERTO_CANDADO))
    except OSError:
        print("Ya hay un simulador corriendo en esta PC. Cerralo antes de abrir otro.")
        return 1
    try:
        correr(simbolos, args.capital, not args.sin_alertas)
    finally:
        candado.close()
    return 0


if __name__ == "__main__":
    from main import _configurar_consola
    _configurar_consola()
    sys.exit(main())
