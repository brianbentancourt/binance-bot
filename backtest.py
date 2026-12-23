# backtest.py
"""Backtester con comisiones y slippage, optimización y validación walk-forward.

Sin esto no hay forma de saber si la estrategia gana o pierde. Reglas que sigue
para no mentir (que es el error habitual de los backtests caseros):

- Sólo usa velas CERRADAS, igual que el bot en vivo.
- La señal de la vela `i` se conoce recién a su cierre: la entrada se ejecuta a
  ese cierre, nunca antes.
- El stop se evalúa desde la vela SIGUIENTE a la de entrada.
- Si dentro de una vela pudieron tocarse el stop y el objetivo, asume que tocó
  el stop (el caso malo), porque con datos OHLC no se sabe el orden real.
- Si la vela abre por debajo del stop (hueco), la salida es al precio de
  apertura, no al del stop.
- Comisiones y slippage se descuentan en las dos puntas.

Uso:
    python backtest.py --symbol BTCUSDT --interval 1h --days 365
    python backtest.py --optimizar
    python backtest.py --walk-forward
"""
import argparse
import csv
import itertools
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np

from metrics import Trade, compute_metrics, format_metrics
from risk import RiskManager, position_notional, floor_step, FIXED_FRACTION, RISK_BASED
from strategy import MovingAverageCrossover, Tendencia, ESTRATEGIAS, crear, parse_params

CACHE_DIR = "data"
# Fracción de cada ventana que se usa para ajustar; el resto es la prueba.
TRAIN_FRAC = 0.7
BASELINE_DEFECTO = os.path.join(CACHE_DIR, "baseline.json")

INTERVALO_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000,
}


# --------------------------------------------------------------------- datos

class Candles:
    """Velas OHLC en arrays paralelos."""

    def __init__(self, filas):
        self.open_time = np.array([int(f[0]) for f in filas], dtype=np.int64)
        self.open = np.array([float(f[1]) for f in filas], dtype=float)
        self.high = np.array([float(f[2]) for f in filas], dtype=float)
        self.low = np.array([float(f[3]) for f in filas], dtype=float)
        self.close = np.array([float(f[4]) for f in filas], dtype=float)

    def __len__(self):
        return self.close.size

    def slice(self, ini, fin):
        c = Candles.__new__(Candles)
        c.open_time = self.open_time[ini:fin]
        c.open = self.open[ini:fin]
        c.high = self.high[ini:fin]
        c.low = self.low[ini:fin]
        c.close = self.close[ini:fin]
        return c

    def fecha(self, i):
        return datetime.fromtimestamp(self.open_time[i] / 1000, tz=timezone.utc)


def _ruta_cache(symbol, interval):
    return os.path.join(CACHE_DIR, f"{symbol}_{interval}.csv")


def _leer_cache(symbol, interval):
    ruta = _ruta_cache(symbol, interval)
    if not os.path.exists(ruta):
        return []
    with open(ruta, newline="") as f:
        return [fila for fila in csv.reader(f) if fila]


def _escribir_cache(symbol, interval, filas):
    os.makedirs(CACHE_DIR, exist_ok=True)
    ruta = _ruta_cache(symbol, interval)
    tmp = ruta + ".tmp"
    with open(tmp, "w", newline="") as f:
        csv.writer(f).writerows(filas)
    os.replace(tmp, ruta)


def descargar_klines(symbol, interval, dias, usar_cache=True, log=print):
    """Baja velas históricas del endpoint público de Binance (no hace falta API key)."""
    from binance.client import Client

    ms = INTERVALO_MS.get(interval)
    if ms is None:
        raise ValueError(f"Intervalo no soportado: {interval}")

    fin = int(time.time() * 1000)
    inicio = fin - dias * 86_400_000

    cacheadas = _leer_cache(symbol, interval) if usar_cache else []
    filas = [f for f in cacheadas if inicio <= int(f[0]) <= fin]
    if cacheadas:
        log(f"Cache: {len(filas)} velas ya descargadas.")
        # Falta lo nuevo (después del cache) y puede faltar lo viejo: si se pide
        # más historia de la guardada, hay que bajar también el tramo anterior.
        # Los tramos quedan siempre pegados al cache, para no dejarle huecos.
        primera, ultima = int(cacheadas[0][0]), int(cacheadas[-1][0])
        tramos = [(ultima + ms, fin)]
        if inicio + ms <= primera:
            tramos.insert(0, (inicio, primera - 1))
    else:
        tramos = [(inicio, fin)]

    cliente = Client()  # sin credenciales: sólo endpoints públicos
    nuevas = []
    for desde, hasta in tramos:
        while desde < hasta:
            lote = cliente.get_klines(symbol=symbol, interval=interval,
                                      startTime=desde, endTime=hasta, limit=1000)
            if not lote:
                break
            nuevas.extend(lote)
            siguiente = int(lote[-1][0]) + ms
            if siguiente <= desde:
                break
            desde = siguiente
            log(f"  descargadas {len(nuevas)} velas nuevas...")
            if len(lote) < 1000:
                break

    if nuevas:
        todas = {int(f[0]): [str(x) for x in f[:5]] for f in cacheadas}
        todas.update({int(f[0]): [str(x) for x in f[:5]] for f in nuevas})
        ordenadas = [todas[k] for k in sorted(todas)]
        _escribir_cache(symbol, interval, ordenadas)
        filas = [f for f in ordenadas if inicio <= int(f[0]) <= fin]

    # La última vela puede estar sin cerrar: se descarta, igual que en vivo.
    if filas and int(filas[-1][0]) + ms > fin:
        filas = filas[:-1]

    if not filas:
        raise RuntimeError("No se pudieron obtener velas.")
    log(f"Total: {len(filas)} velas cerradas "
        f"({datetime.fromtimestamp(int(filas[0][0]) / 1000, tz=timezone.utc):%Y-%m-%d} -> "
        f"{datetime.fromtimestamp(int(filas[-1][0]) / 1000, tz=timezone.utc):%Y-%m-%d})")
    return Candles(filas)


# ---------------------------------------------------------------- backtester

def run_backtest(candles, strategy, *, trailing_stop, capital,
                 fee_rate=0.001, slippage=0.0005,
                 sizing_mode=FIXED_FRACTION, risk_pct=0.1, max_position_pct=0.25,
                 min_notional=5.0, step_size=0.0,
                 exit_on_cross=False, take_profit=0.0,
                 risk_cfg=None, entry_from=0, cerrar_al_final=False):
    """Simula la estrategia y devuelve (trades, equity_final, estado_riesgo).

    `cerrar_al_final` vende en la última vela lo que haya quedado abierto. Sin
    eso, una posición abierta desaparece del resultado, y en estrategias de
    tendencia suele ser justo la más grande."""
    exit_on_cross = exit_on_cross or getattr(strategy, "sale_por_senal", False)
    nombre = getattr(strategy, "nombre", "ma_cross")
    compras, ventas = strategy.signals(candles.close)
    n = len(candles)

    gestor = RiskManager(risk_cfg or {"usdt_amount": capital})
    estado_riesgo = {"day": None, "day_pnl": 0.0, "day_trades": 0,
                     "halted": False, "halt_reason": "", "realized_pnl": 0.0,
                     "consecutive_losses": 0, "peak_equity": capital}

    trades = []
    equity = capital
    pos = None

    for i in range(n):
        dia = datetime.fromtimestamp(candles.open_time[i] / 1000,
                                     tz=timezone.utc).strftime("%Y-%m-%d")
        gestor.rollover(estado_riesgo, dia)
        salio_en_esta_vela = False

        # ---------------------------------------------------- gestión de salida
        if pos is not None:
            stop = pos["highest"] * (1 - trailing_stop)
            salida = None

            if candles.open[i] <= stop:
                # Hueco a la baja: se sale a la apertura, peor que el stop.
                salida = (candles.open[i], "trailing_stop_gap")
            elif candles.low[i] <= stop:
                salida = (stop, "trailing_stop")
            elif take_profit and candles.high[i] >= pos["entry"] * (1 + take_profit):
                salida = (pos["entry"] * (1 + take_profit), "take_profit")
            elif exit_on_cross and ventas[i]:
                salida = (candles.close[i], nombre)
            if salida is None and cerrar_al_final and i == n - 1:
                salida = (candles.close[i], "fin_de_datos")

            if salida is not None:
                precio, motivo = salida
                precio_eff = precio * (1 - slippage)
                bruto = pos["qty"] * precio_eff
                neto = bruto * (1 - fee_rate)
                comisiones = pos["cost"] * fee_rate + bruto * fee_rate
                pnl = neto - pos["cost"]
                equity += pnl

                trades.append(Trade(
                    entry_time=pos["entry_time"], exit_time=candles.fecha(i),
                    entry_price=pos["entry"], exit_price=precio_eff,
                    qty=pos["qty"], cost=pos["cost"], revenue=neto,
                    fees=comisiones, reason=motivo,
                ))
                gestor.register_trade(estado_riesgo, pnl, dia)
                pos = None
                salio_en_esta_vela = True
            else:
                pos["highest"] = max(pos["highest"], candles.high[i])

        if cerrar_al_final and i == n - 1:
            break  # abrir para cerrar en la misma vela sólo sumaría comisiones

        # ---------------------------------------------------- gestión de entrada
        if pos is None and not salio_en_esta_vela and i >= entry_from and compras[i]:
            puede, _ = gestor.can_open(estado_riesgo)
            if not puede:
                continue

            nominal = position_notional(sizing_mode, equity, risk_pct,
                                        trailing_stop, max_position_pct)
            nominal = min(nominal, equity)  # sin apalancamiento
            if nominal < min_notional:
                continue

            precio_eff = candles.close[i] * (1 + slippage)
            qty = nominal / precio_eff
            if step_size:
                qty = floor_step(qty, step_size)
                nominal = qty * precio_eff
                if nominal < min_notional:
                    continue
            qty_neta = qty * (1 - fee_rate)  # la comisión de compra se cobra en BTC

            pos = {"entry": precio_eff, "entry_time": candles.fecha(i),
                   "qty": qty_neta, "cost": nominal, "highest": precio_eff}

    return trades, equity, estado_riesgo


# --------------------------------------------------------------- optimización

def _estrategia_de(params):
    """Estrategia que describe una combinación de la grilla."""
    if "periodo" in params:
        return Tendencia(params["periodo"])
    return MovingAverageCrossover(params["ma_fast"], params["ma_slow"])


def grid_search(candles, grid, *, capital, metrica="profit_factor",
                min_trades=10, entry_from=0, **kw):
    """Prueba todas las combinaciones y devuelve (mejores_params, ranking)."""
    resultados = []
    claves = list(grid)
    for combo in itertools.product(*(grid[k] for k in claves)):
        params = dict(zip(claves, combo))
        if "ma_fast" in params and params["ma_fast"] >= params["ma_slow"]:
            continue
        strat = _estrategia_de(params)
        trades, _, _ = run_backtest(
            candles, strat, trailing_stop=params["trailing_stop"],
            capital=capital, entry_from=entry_from, **kw)
        m = compute_metrics(trades, capital)
        resultados.append((params, m))

    validos = [(p, m) for p, m in resultados if m["n_trades"] >= min_trades]
    if not validos:
        return None, resultados

    def clave(item):
        m = item[1]
        v = m[metrica]
        return -1e9 if v == float("inf") and m["total_pnl"] <= 0 else v

    validos.sort(key=clave, reverse=True)
    return validos[0][0], validos


def walk_forward(candles, grid, *, capital, n_ventanas=4, train_frac=TRAIN_FRAC,
                 metrica="profit_factor", min_trades=5, warmup=200, log=print, **kw):
    """Optimiza en un tramo y evalúa en el siguiente, que nunca se usó para elegir.

    Es la única forma de detectar sobreajuste: unos parámetros que ganan en el
    pasado completo casi siempre fallan en vivo."""
    n = len(candles)
    seg = n // n_ventanas
    if seg < warmup * 2:
        raise ValueError("No hay suficientes velas para ese número de ventanas.")

    trades_oos = []
    filas = []
    for k in range(n_ventanas):
        ini, fin = k * seg, (k + 1) * seg
        corte = ini + int(seg * train_frac)

        train = candles.slice(ini, corte)
        mejores, _ = grid_search(train, grid, capital=capital, metrica=metrica,
                                 min_trades=min_trades, **kw)
        if mejores is None:
            log(f"  Ventana {k + 1}: ningún set de parámetros llegó a {min_trades} "
                f"operaciones en el tramo de ajuste. Se saltea.")
            filas.append((k + 1, None, None, None))
            continue

        # El tramo de prueba arranca con velas previas sólo para calentar las
        # medias; las entradas se habilitan recién a partir del corte.
        desde = max(ini, corte - warmup)
        test = candles.slice(desde, fin)
        strat = _estrategia_de(mejores)
        t_oos, _, _ = run_backtest(test, strat, trailing_stop=mejores["trailing_stop"],
                                   capital=capital, entry_from=corte - desde, **kw)
        m_oos = compute_metrics(t_oos, capital)
        trades_oos.extend(t_oos)
        filas.append((k + 1, mejores, m_oos, (candles.fecha(corte), candles.fecha(fin - 1))))

        log(f"  Ventana {k + 1}: params={mejores} → fuera de muestra: "
            f"{m_oos['n_trades']} ops, PnL {m_oos['total_pnl']:+.2f}, "
            f"PF {m_oos['profit_factor']:.2f}")

    return trades_oos, filas


# ------------------------------------------------------------- línea base

def guardar_baseline(ruta, m, params, args, origen, dias):
    """Guarda lo que el backtest predice, para que monitor.py pueda comparar
    contra ello el rendimiento real."""
    import json

    if not m["n_trades"]:
        print("No se guarda la línea base: el backtest no cerró ninguna operación.")
        return False

    datos = {
        "generado": datetime.now(timezone.utc).isoformat(),
        "origen": origen,
        "symbol": args.symbol,
        "interval": args.interval,
        "dias": dias,
        "capital": args.capital,
        "params": params,
        "costos": {"fee_rate": args.fee, "slippage": args.slippage},
        "n_trades": m["n_trades"],
        "win_rate": m["win_rate"],
        "mean_pnl_pct": m["mean_pnl_pct"],
        "stdev_pnl_pct": m["stdev_pnl_pct"],
        "expectancy": m["expectancy"],
        "profit_factor": (None if m["profit_factor"] == float("inf")
                          else m["profit_factor"]),
        "max_drawdown_pct": m["max_drawdown_pct"],
        "trades_por_dia": m["n_trades"] / dias if dias else 0.0,
    }
    os.makedirs(os.path.dirname(ruta) or ".", exist_ok=True)
    tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(datos, f, indent=2, ensure_ascii=False)
    os.replace(tmp, ruta)
    print(f"\nLínea base guardada en {ruta} (origen: {origen}).")
    print("monitor.py la va a usar para avisarte si lo real se aparta de lo previsto.")
    return True


# ----------------------------------------------------------------------- CLI

def main(argv=None):
    p = argparse.ArgumentParser(description="Backtester del bot de trading")
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--interval", default="1h")
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--capital", type=float, default=1000.0)
    p.add_argument("--estrategia", choices=sorted(ESTRATEGIAS), default="ma_cross")
    p.add_argument("--param", action="append", default=[], metavar="CLAVE=VALOR",
                   help="parámetro de la estrategia (salvo ma_cross); repetible")
    p.add_argument("--ma-fast", type=int, default=10)
    p.add_argument("--ma-slow", type=int, default=50)
    p.add_argument("--trailing-stop", type=float, default=0.02)
    p.add_argument("--take-profit", type=float, default=0.0)
    p.add_argument("--exit-on-cross", action="store_true",
                   help="cerrar también cuando las medias se cruzan a la baja")
    p.add_argument("--fee", type=float, default=0.001, help="comisión por lado (0.001 = 0.1%%)")
    p.add_argument("--slippage", type=float, default=0.0005)
    p.add_argument("--sizing", choices=[FIXED_FRACTION, RISK_BASED], default=FIXED_FRACTION)
    p.add_argument("--risk", type=float, default=0.1)
    p.add_argument("--max-position", type=float, default=0.25)
    p.add_argument("--optimizar", action="store_true")
    p.add_argument("--walk-forward", action="store_true")
    p.add_argument("--ventanas", type=int, default=4)
    p.add_argument("--metrica", default="profit_factor",
                   choices=["profit_factor", "total_pnl", "expectancy",
                            "retorno_sobre_volatilidad"])
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--guardar-baseline", nargs="?", const=BASELINE_DEFECTO,
                   metavar="RUTA",
                   help="guarda las métricas como línea base para monitor.py")
    args = p.parse_args(argv)

    if (args.optimizar or args.walk_forward) and args.estrategia not in ("ma_cross", "tendencia"):
        p.error("--optimizar y --walk-forward sólo admiten ma_cross y tendencia")

    candles = descargar_klines(args.symbol, args.interval, args.days,
                               usar_cache=not args.no_cache)

    comunes = dict(fee_rate=args.fee, slippage=args.slippage,
                   sizing_mode=args.sizing, risk_pct=args.risk,
                   max_position_pct=args.max_position,
                   exit_on_cross=args.exit_on_cross, take_profit=args.take_profit,
                   cerrar_al_final=True)

    grid = {
        "ma_fast": [5, 8, 10, 12, 15, 20, 25],
        "ma_slow": [30, 40, 50, 60, 80, 100, 150],
        "trailing_stop": [0.01, 0.015, 0.02, 0.03, 0.05],
    }

    if args.estrategia == "tendencia":
        grid = {"periodo": [50, 75, 100, 125, 150, 200],
                "trailing_stop": [args.trailing_stop]}

    if args.walk_forward:
        print(f"\n=== Validación walk-forward ({args.ventanas} ventanas) ===")
        print("Se ajustan los parámetros en un tramo y se miden en el siguiente,")
        print("que nunca se usó para elegirlos.\n")
        trades, _ = walk_forward(candles, grid, capital=args.capital,
                                 n_ventanas=args.ventanas, metrica=args.metrica,
                                 **comunes)
        print()
        m = compute_metrics(trades, args.capital)
        print(format_metrics(m, "Resultado FUERA DE MUESTRA (el único que vale)"))
        if args.guardar_baseline:
            # La línea base honesta sale de acá: son los únicos números que
            # no vieron los datos con los que se eligieron los parámetros.
            #
            # Los días son sólo los tramos de prueba, no el periodo completo:
            # las operaciones ocurrieron ahí nomás. Usar args.days subestimaría
            # la frecuencia y el monitor alertaría por una divergencia falsa.
            dias_oos = args.days * (1.0 - TRAIN_FRAC)
            guardar_baseline(args.guardar_baseline, m, {"walk_forward": True},
                             args, "walk-forward (fuera de muestra)", dias_oos)
        return 0

    if args.optimizar:
        print("\n=== Optimización sobre todo el histórico ===")
        print("OJO: estos números están sobreajustados por definición. Sirven para")
        print("acotar el rango de búsqueda, no para decidir. Usá --walk-forward.\n")
        mejores, ranking = grid_search(candles, grid, capital=args.capital,
                                       metrica=args.metrica, **comunes)
        if mejores is None:
            print("Ninguna combinación alcanzó el mínimo de operaciones.")
            return 1
        print(f"Mejores parámetros por {args.metrica}: {mejores}\n")
        print("Top 10:")
        for params, m in ranking[:10]:
            pf = "inf" if m["profit_factor"] == float("inf") else f"{m['profit_factor']:.2f}"
            print(f"  {params}  ops={m['n_trades']:3d}  PnL={m['total_pnl']:+9.2f}  "
                  f"PF={pf:>5}  DD={m['max_drawdown_pct'] * 100:5.1f}%")
        print()
        strat = _estrategia_de(mejores)
        trades, _, _ = run_backtest(candles, strat,
                                    trailing_stop=mejores["trailing_stop"],
                                    capital=args.capital, **comunes)
        m = compute_metrics(trades, args.capital)
        print(format_metrics(m, "Con los mejores parámetros (sobreajustado)"))
        if args.guardar_baseline:
            print("\nOJO: esta línea base está sobreajustada. Para compararla "
                  "con la realidad conviene generarla con --walk-forward.")
            guardar_baseline(args.guardar_baseline, m, mejores, args,
                             "optimización (sobreajustada)", args.days)
        return 0

    params = parse_params(args.param)
    if args.estrategia == "ma_cross":
        strat = MovingAverageCrossover(args.ma_fast, args.ma_slow)
        params = {"ma_fast": args.ma_fast, "ma_slow": args.ma_slow}
    else:
        strat = crear(args.estrategia, **params)
        if args.estrategia == "tendencia":
            params = {"tendencia_periodo": strat.periodo}
    detalle = " ".join(f"{k}={v}" for k, v in params.items())
    trades, equity, estado = run_backtest(candles, strat,
                                          trailing_stop=args.trailing_stop,
                                          capital=args.capital, **comunes)
    m = compute_metrics(trades, args.capital)
    print()
    print(format_metrics(m,
                         f"{args.symbol} {args.interval} "
                         f"{args.estrategia} {detalle} trailing "
                         f"{args.trailing_stop * 100:.1f}%"))
    if estado.get("halted"):
        print(f"\nEl bot se habría frenado por riesgo: {estado['halt_reason']}")
    if trades:
        print("\nMotivos de salida:")
        motivos = {}
        for t in trades:
            motivos[t.reason] = motivos.get(t.reason, 0) + 1
        for motivo, cuenta in sorted(motivos.items(), key=lambda x: -x[1]):
            print(f"  {motivo:20s} {cuenta:4d}  ({cuenta / len(trades) * 100:.1f}%)")
    if args.guardar_baseline:
        guardar_baseline(args.guardar_baseline, m,
                         {"estrategia": args.estrategia, **params,
                          "trailing_stop": args.trailing_stop},
                         args, "corrida simple", args.days)
    return 0



def _configurar_consola():
    """En Windows la consola suele ser cp1252 y revienta al imprimir los emojis
    del log (UnicodeEncodeError). Forzamos UTF-8 con reemplazo."""
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

if __name__ == "__main__":
    _configurar_consola()
    sys.exit(main())
