# testnet_check.py
"""Prueba de integración contra la testnet de Binance.

Ejecuta el ciclo completo de órdenes con dinero de mentira, usando el MISMO
código que el bot en producción: comprar, verificar que la cantidad guardada
coincide con la que Binance acreditó de verdad, colocar el stop, subirlo,
cancelarlo y vender.

Es lo único que valida el código de órdenes: los tests unitarios corren contra
un cliente simulado, o sea contra suposiciones sobre cómo responde Binance.

    python testnet_check.py              corre la prueba
    python testnet_check.py --usdt 20    con otro tamaño
    python testnet_check.py --limpiar    cancela órdenes y cierra lo que haya quedado

NUNCA corre fuera de testnet: hay una guarda dura al inicio.
"""
import argparse
import sys
import time

from config import load_config, validate_config
from logger import set_log_file
from strategy import Strategy
from main import Bot
from risk import RiskManager

# Las operaciones de esta prueba no son señales reales: van aparte.
LOG_PRUEBA = "trades_testnet_check.csv"

fallos = []
pasos = []


def paso(nombre, cond, detalle="", contexto=""):
    """`detalle` explica el fallo y sólo se muestra si falla.
    `contexto` son datos útiles que se muestran siempre."""
    ok = bool(cond)
    pasos.append((nombre, ok, detalle))
    linea = ("  OK    " if ok else "  FALLA ") + nombre
    extra = contexto if ok else (detalle or contexto)
    if extra:
        linea += f"\n          {extra}"
    print(linea)
    if not ok:
        fallos.append(nombre)
    return ok


class SiempreCompra(Strategy):
    """Estrategia de prueba: fuerza una entrada sin esperar un cruce real.

    Sólo se sustituye la señal; todo el resto del camino (dimensionado,
    comisiones, stop, registro) es el código de producción."""

    def should_buy(self, closes):
        return True

    def should_sell(self, closes):
        return False


def _guarda_testnet(cfg, bot=None):
    """Aborta si algo sugiere que no estamos en testnet."""
    if not cfg.get("testnet"):
        raise SystemExit(
            "ABORTADO: 'testnet' está en false.\n"
            "Este script coloca órdenes reales de compra y venta. Sólo corre en testnet.\n"
            "Activá el modo testnet en la configuración antes de usarlo.")
    if bot is not None:
        cliente = bot.client
        # `API_URL` vale lo mismo en los dos modos: no sirve para distinguirlos.
        # Lo que decide es el flag del cliente y la URL que realmente construye.
        if getattr(cliente, "testnet", None) is not True:
            raise SystemExit("ABORTADO: el cliente de Binance no está en modo testnet.")
        try:
            uri = cliente._create_api_uri("ping")
        except Exception:
            uri = ""   # método interno: si cambia en otra versión, no bloqueamos por eso
        if uri and "testnet" not in uri.lower():
            raise SystemExit(f"ABORTADO: las llamadas irían a {uri}, que no es testnet.")


def preparar(monto):
    cfg = load_config()
    _guarda_testnet(cfg)

    problemas = validate_config(cfg)
    if problemas:
        raise SystemExit("Configuración inválida:\n  - " + "\n  - ".join(problemas))

    bot = Bot()
    if not bot.setup():
        raise SystemExit("No se pudo conectar. Revisá las claves de testnet.")
    _guarda_testnet(bot.cfg, bot)

    # Archivo propio: estas operaciones son de una prueba forzada, no señales
    # reales. Mezclarlas con el historial de testnet ensuciaría después la
    # comparación contra el backtest.
    set_log_file(LOG_PRUEBA)
    print(f"(las operaciones de esta prueba se registran en {LOG_PRUEBA}, "
          f"no en tu historial de testnet)")

    # Tamaño fijo y chico para la prueba, sin tocar tu configuración guardada.
    bot.cfg["usdt_amount"] = monto
    bot.cfg["risk"] = 1.0
    bot.cfg["sizing_mode"] = "fixed_fraction"
    bot.cfg["max_daily_loss_pct"] = 0.0
    bot.cfg["max_drawdown_pct"] = 0.0
    bot.riesgo = RiskManager(bot.cfg)
    return bot


def limpiar(bot):
    """Cancela órdenes abiertas y cierra cualquier posición que haya quedado."""
    base = bot.symbol_info["baseAsset"]
    print("\n--- Limpieza ---")
    try:
        abiertas = bot.client.get_open_orders(symbol=bot.cfg["symbol"])
    except Exception as e:
        print(f"  No se pudieron leer las órdenes abiertas: {e}")
        abiertas = []
    for o in abiertas:
        print(f"  Cancelando orden {o['orderId']} ({o['type']} {o['side']})")
        bot._cancelar_orden(o["orderId"], "limpieza")

    libre, bloqueado = bot._free_locked(base)
    precio = bot._get_price()
    total = libre + bloqueado
    if total * precio >= bot.symbol_info["min_notional"]:
        qty = bot._floor_step(libre)
        print(f"  Vendiendo {bot._fmt_qty(qty)} {base} que quedaron sueltos...")
        bot.client.order_market_sell(symbol=bot.cfg["symbol"],
                                     quantity=bot._fmt_qty(qty))
    else:
        print(f"  No queda posición vendible ({bot._fmt_qty(total)} {base}).")

    bot._go_flat()
    bot._save_state(quiet=True)
    print("  Estado local reseteado.")


def correr(bot):
    base = bot.symbol_info["baseAsset"]
    quote = bot.symbol_info["quoteAsset"]

    print("\n=== 1. Cuenta ===")
    usdt = bot._free(quote)
    libre_b, bloq_b = bot._free_locked(base)
    precio = bot._get_price()
    cuenta = bot.client.get_account()
    maker = int(cuenta.get("makerCommission") or 0)
    taker = int(cuenta.get("takerCommission") or 0)
    cuenta_sin_comisiones = maker == 0 and taker == 0

    print(f"  {quote}: {usdt:.2f}   {base}: {bot._fmt_qty(libre_b)} "
          f"(+{bot._fmt_qty(bloq_b)} bloqueado)")
    print(f"  Precio {bot.cfg['symbol']}: {bot._fmt_price(precio)}")
    print(f"  Tipo de stop que acepta el símbolo: {bot.symbol_info['tipo_stop']}")
    print(f"  Comisión de la cuenta: maker {maker} bps / taker {taker} bps")
    if cuenta_sin_comisiones:
        print("  AVISO: comisión cero. El manejo de comisiones NO se va a validar acá.")

    objetivo = bot.cfg["usdt_amount"]
    if not paso("hay saldo suficiente para la prueba", usdt >= objetivo,
                detalle=f"hacen falta {objetivo:.2f} {quote} y hay {usdt:.2f}. "
                        f"Pedí fondos en testnet.binance.vision",
                contexto=f"necesita {objetivo:.2f} {quote}, hay {usdt:.2f}"):
        return

    print("\n=== 2. Estado inicial ===")
    bot._load_state()
    if not paso("se pudo reconciliar el estado con la cuenta", bot._reconcile()):
        return
    if not paso("se parte sin posición abierta", float(bot.state.get("qty") or 0) == 0,
                detalle="hay una posición previa; corré  python testnet_check.py --limpiar"):
        return

    print("\n=== 3. Compra a mercado ===")
    # La cuenta de testnet viene con saldo previo: hay que medir la DIFERENCIA,
    # no el balance absoluto, o los chequeos pasan por el motivo equivocado.
    saldo_previo = sum(bot._free_locked(base))
    print(f"  {base} en la cuenta antes de comprar: {bot._fmt_qty(saldo_previo)}")

    bot.strat = SiempreCompra()
    closes, candle_ts = bot._velas_cerradas()

    # El bot no opera dos veces la misma vela (guarda anti-recompra). Como acá
    # la entrada es forzada, hay que limpiar esa marca: con velas de 1h, dos
    # corridas seguidas caen en la misma vela y la compra se saltearía en
    # silencio. En producción la guarda es correcta y no se toca.
    if bot.state.get("last_signal_candle") == candle_ts:
        print("  La vela actual ya fue operada por una corrida anterior; "
              "se limpia la marca para poder forzar la entrada.")
        bot.state["last_signal_candle"] = None

    puede, motivo_riesgo = bot.riesgo.can_open(bot.state)
    if not paso("la gestión de riesgo permite abrir", puede,
                detalle=f"{motivo_riesgo}. Si es un freno viejo, borrá 'halted' "
                        f"de state.json o usá el botón Reanudar en la GUI"):
        return

    bot._intentar_compra(closes, candle_ts, precio, usdt)

    qty_estado = float(bot.state.get("qty") or 0.0)
    if not paso("la compra se ejecutó", qty_estado > 0,
                detalle=f"no se colocó ninguna orden. Nocional pedido: "
                        f"{bot.cfg['usdt_amount']:.2f} {quote}, mínimo del símbolo: "
                        f"{bot.symbol_info['min_notional']:.2f}. "
                        f"Revisá los mensajes del bot más arriba"):
        return
    print(f"  Entrada: {bot._fmt_qty(qty_estado)} {base} @ "
          f"{bot._fmt_price(bot.state['entry_price'])}  (costo {bot.state['cost']:.2f} {quote})")

    # --- La verificación que motivó todo esto ---
    time.sleep(1.5)  # dar tiempo a que el balance se refleje
    recibido = sum(bot._free_locked(base)) - saldo_previo
    paso("la cantidad guardada coincide con la que Binance acreditó de verdad",
         abs(recibido - qty_estado) <= bot.symbol_info["step_size"],
         detalle="si el estado fuera mayor, la venta fallaría por saldo insuficiente",
         contexto=f"estado={bot._fmt_qty(qty_estado)}  "
                  f"acreditado={bot._fmt_qty(recibido)}")
    if cuenta_sin_comisiones:
        print("  NOTA: esta cuenta tiene comisión 0, así que este chequeo NO valida")
        print("        el descuento de comisiones. Ver el aviso del final.")

    print("\n=== 4. Stop en el exchange ===")
    stop_id = bot.state.get("stop_order_id")
    if paso("el stop quedó colocado", stop_id is not None):
        abiertas = bot.client.get_open_orders(symbol=bot.cfg["symbol"])
        ids = [o["orderId"] for o in abiertas]
        paso("el stop aparece entre las órdenes abiertas de Binance", stop_id in ids,
             contexto=f"orden {stop_id}")
        orden = next((o for o in abiertas if o["orderId"] == stop_id), None)
        if orden:
            esperado = bot.state["entry_price"] * (1 - bot.cfg["trailing_stop"])
            real_stop = float(orden["stopPrice"])
            print(f"  Tipo: {orden['type']}  disparo: {real_stop}  "
                  f"cantidad: {orden['origQty']}")
            paso("el precio de disparo es el esperado",
                 abs(real_stop - esperado) <= bot.symbol_info["tick_size"] * 2,
                 contexto=f"esperado ~{bot._fmt_price(esperado)}, puesto {real_stop}")

    print("\n=== 5. Subir el trailing (cancelar y recolocar) ===")
    stop_previo = bot.state.get("stop_order_id")
    precio_previo = float(bot.state.get("stop_price") or 0)

    # El máximo nuevo tiene que ser realista: el stop resultante debe quedar
    # POR DEBAJO del precio actual, que es lo único que Binance acepta. Subir
    # el máximo más que el trailing daría un stop imposible.
    subida = bot.cfg["trailing_stop"] / 2
    maximo = precio * (1 + subida)
    bot.state["highest_price_since_buy"] = maximo
    print(f"  Simulando un máximo de {bot._fmt_price(maximo)} "
          f"(stop resultante {bot._fmt_price(maximo * (1 - bot.cfg['trailing_stop']))}, "
          f"por debajo del precio {bot._fmt_price(precio)})")
    bot._trail_stop(precio)
    stop_nuevo = bot.state.get("stop_order_id")
    paso("se recolocó el stop con otro id", stop_nuevo and stop_nuevo != stop_previo,
         contexto=f"antes {stop_previo}, ahora {stop_nuevo}")
    paso("el nuevo disparo es más alto",
         float(bot.state.get("stop_price") or 0) > precio_previo,
         contexto=f"{bot._fmt_price(precio_previo)} -> "
                  f"{bot._fmt_price(float(bot.state.get('stop_price') or 0))}")
    abiertas = bot.client.get_open_orders(symbol=bot.cfg["symbol"])
    paso("no quedó ningún stop duplicado", len(abiertas) == 1,
         detalle=f"{len(abiertas)} órdenes abiertas, debería haber 1")

    print("\n=== 6. Venta a mercado (cancela el stop primero) ===")
    bot._vender_a_mercado("prueba_testnet")
    paso("el estado quedó plano", float(bot.state.get("qty") or 0) == 0)
    paso("el stop se limpió del estado", bot.state.get("stop_order_id") is None)
    abiertas = bot.client.get_open_orders(symbol=bot.cfg["symbol"])
    paso("no quedaron órdenes colgadas en Binance", not abiertas,
         detalle=f"quedaron: {[o['orderId'] for o in abiertas]}")

    time.sleep(1.5)
    saldo_final = sum(bot._free_locked(base))
    sobrante = saldo_final - saldo_previo
    paso("el saldo volvió a como estaba antes de la prueba",
         abs(sobrante) <= bot.symbol_info["step_size"] * 2,
         detalle="un resto mínimo es polvo y es normal; uno grande no",
         contexto=f"antes {bot._fmt_qty(saldo_previo)}  ahora {bot._fmt_qty(saldo_final)}  "
                  f"(diferencia {bot._fmt_qty(sobrante)})")

    print("\n=== 7. Registro ===")
    from logger import read_trades, log_file
    filas = read_trades()
    print(f"  Archivo: {log_file()}")
    paso("se registraron la compra y la venta", len(filas) >= 2)
    for fila in filas[-2:]:
        print(f"    {fila['action']:4s} {fila['price']:>12} x {fila['quantity']:>10}  "
              f"pnl={fila['pnl'] or '-':>8}  [{fila['reason']}]")

    if cuenta_sin_comisiones:
        print("\n--- Qué NO validó esta prueba ---")
        print("  La cuenta opera con comisión cero, así que el descuento de comisiones")
        print("  (el bug original: Binance cobra la comisión de compra EN BTC, y vender")
        print("  la cantidad bruta falla por saldo insuficiente) no se ejerció: no hubo")
        print("  comisión que descontar. En Binance real, con 0.1% por lado, ese camino")
        print("  sí se activa. Lo cubren los tests unitarios, pero contra un cliente")
        print("  simulado. Es el único punto que queda sin verificar contra el exchange.")


def probar_disparo(bot, minutos, disparo_pct):
    """Deja que el stop salte SOLO y verifica que el bot lo detecte.

    La prueba normal coloca el stop y lo cancela. Acá se pone muy pegado al
    precio y se espera a que el mercado lo cruce, para ejercitar
    `_revisar_stop()`: el camino que cierra la posición cuando el stop se
    ejecuta sin que el bot lo pida. Es lo que actúa cuando el precio se va en
    contra y nadie está mirando, y es lo único de la maquinaria de stops que
    no se valida de otra forma.
    """
    base = bot.symbol_info["baseAsset"]
    quote = bot.symbol_info["quoteAsset"]

    print("\n=== Prueba de disparo real del stop ===")
    precio = bot._get_price()
    saldo_previo = sum(bot._free_locked(base))

    bot.cfg["trailing_stop"] = disparo_pct
    bot.strat = SiempreCompra()
    closes, candle_ts = bot._velas_cerradas()
    bot.state["last_signal_candle"] = None
    bot._intentar_compra(closes, candle_ts, precio, bot._free(quote))

    if not paso("la compra se ejecutó", float(bot.state.get("qty") or 0) > 0):
        return
    if not paso("el stop quedó colocado", bot.state.get("stop_order_id")):
        limpiar(bot)
        return

    stop = float(bot.state["stop_price"])
    print(f"  Stop en {bot._fmt_price(stop)} ({disparo_pct * 100:.3f}% debajo de "
          f"{bot._fmt_price(precio)}). Esperando hasta {minutos} min a que el "
          f"mercado lo cruce...")

    limite = time.time() + minutos * 60
    disparado = False
    while time.time() < limite:
        time.sleep(10)
        try:
            actual = bot._get_price()
            print(f"    precio {bot._fmt_price(actual)}  |  stop "
                  f"{bot._fmt_price(stop)}  |  faltan "
                  f"{int((limite - time.time()) / 60)} min   ", end="\r")
            if bot._revisar_stop():
                disparado = True
                break
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"\n  Error consultando: {e}")
    print()

    if not disparado:
        paso("el stop se disparó solo", False,
             detalle=f"no saltó en {minutos} minutos: el precio no bajó lo suficiente. "
                     f"No es un fallo del bot. Reintentá, o usá --disparo-pct más chico "
                     f"o --disparo-min más largo")
        limpiar(bot)
        return

    paso("el bot detectó que el stop se ejecutó solo", True)
    paso("el estado quedó plano", float(bot.state.get("qty") or 0) == 0)
    abiertas = bot.client.get_open_orders(symbol=bot.cfg["symbol"])
    paso("no quedaron órdenes abiertas", not abiertas,
         detalle=f"quedaron: {[o['orderId'] for o in abiertas]}")

    from logger import read_trades
    filas = read_trades()
    ultima = filas[-1] if filas else {}
    paso("la venta quedó registrada como trailing_stop",
         (ultima.get("reason") or "").startswith("trailing_stop"),
         contexto=f"reason={ultima.get('reason')}  pnl={ultima.get('pnl')}")

    time.sleep(1.5)
    saldo_final = sum(bot._free_locked(base))
    paso("el saldo volvió a como estaba antes",
         abs(saldo_final - saldo_previo) <= bot.symbol_info["step_size"] * 2,
         contexto=f"antes {bot._fmt_qty(saldo_previo)}  ahora {bot._fmt_qty(saldo_final)}")


def main(argv=None):
    p = argparse.ArgumentParser(description="Prueba de integración contra testnet")
    p.add_argument("--usdt", type=float, default=15.0,
                   help="tamaño de la operación de prueba (mínimo 5)")
    p.add_argument("--limpiar", action="store_true",
                   help="cancelar órdenes y cerrar lo que haya quedado abierto")
    p.add_argument("--probar-disparo", action="store_true",
                   help="dejar que el stop salte solo y verificar que el bot lo detecte")
    p.add_argument("--disparo-pct", type=float, default=0.0005,
                   help="qué tan pegado al precio se pone el stop (0.0005 = 0.05%%)")
    p.add_argument("--disparo-min", type=int, default=5,
                   help="minutos a esperar a que el mercado cruce el stop")
    args = p.parse_args(argv)

    if args.usdt < 6:
        raise SystemExit("Usá al menos 6 USDT: el mínimo de Binance es 5 y las "
                         "comisiones tienen que caber.")

    print("=" * 62)
    print("  PRUEBA DE INTEGRACIÓN — TESTNET DE BINANCE (dinero de mentira)")
    print("=" * 62)

    bot = preparar(args.usdt)

    if args.limpiar:
        bot._load_state()
        limpiar(bot)
        return 0

    try:
        if args.probar_disparo:
            probar_disparo(bot, args.disparo_min, args.disparo_pct)
        else:
            correr(bot)
    finally:
        print("\n" + "=" * 62)
        if fallos:
            print(f"FALLARON {len(fallos)} de {len(pasos)}: {fallos}")
            print("\nSi quedó algo abierto:  python testnet_check.py --limpiar")
        else:
            print(f"Los {len(pasos)} chequeos pasaron.")
            print("El ciclo completo de órdenes funciona contra Binance de verdad.")
    return 1 if fallos else 0


def _configurar_consola():
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


if __name__ == "__main__":
    _configurar_consola()
    sys.exit(main())
