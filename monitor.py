# monitor.py
"""Vigilancia del bot: latido, estado de riesgo y divergencia contra el backtest.

No necesita credenciales de Binance. Lee sólo archivos locales que escribe el
bot (`state.json`, `trades.csv`) más la línea base del backtest
(`data/baseline.json`). Es deliberado: un proceso que vigila no tiene por qué
poder tocar la cuenta.

Uso:
    python monitor.py                    un chequeo y sale
    python monitor.py --watch            revisa cada 5 minutos
    python monitor.py --watch --cada 60  revisa cada minuto
    python monitor.py --sin-alertas      sólo imprime, no manda a Telegram
"""
import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from config import config_simulacion, load_config, modo, state_file, trades_file
from logger import read_trades
from metrics import compute_metrics
from notifier import Notifier

BASELINE_POR_DEFECTO = os.path.join("data", "baseline.json")

# Umbrales de la prueba estadística de divergencia.
Z_AVISO = 2.0
Z_ALERTA = 3.0
MIN_TRADES_DIVERGENCIA = 20


@dataclass
class Hallazgo:
    nivel: str      # ok | info | warn | alert
    clave: str      # para deduplicar las alertas repetidas
    titulo: str
    detalle: str = ""

    def texto(self):
        return f"{self.titulo}\n{self.detalle}".strip()


# ------------------------------------------------------------------ utilidades

def _cargar_json(ruta):
    if not os.path.exists(ruta):
        return None
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _fecha(texto):
    """Parsea un timestamp ISO tolerando los que no traen zona horaria."""
    if not texto:
        return None
    try:
        d = datetime.fromisoformat(str(texto))
    except ValueError:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


def _z_proporcion(exitos, n, p0):
    """Cuántos desvíos se aparta la tasa observada de la esperada."""
    if n <= 0 or not (0 < p0 < 1):
        return None
    se = math.sqrt(p0 * (1 - p0) / n)
    return ((exitos / n) - p0) / se if se > 0 else None


def _z_media(media_obs, n, media0, desvio0):
    """Lo mismo para una media, usando el desvío por operación del backtest."""
    if n < 2 or desvio0 <= 0:
        return None
    return (media_obs - media0) / (desvio0 / math.sqrt(n))


def _nivel_por_z(z):
    a = abs(z)
    if a >= Z_ALERTA:
        return "alert"
    if a >= Z_AVISO:
        return "warn"
    return "ok"


# --------------------------------------------------------------------- chequeos

def revisar_latido(state, cfg, ahora):
    """¿El bot sigue vivo? El bot escribe `heartbeat` en cada ciclo."""
    latido = state.get("heartbeat")
    if not latido:
        return Hallazgo("info", "latido_ausente", "El bot no registró ningún latido.",
                        "O nunca se arrancó desde esta versión, o está detenido.")
    edad = ahora - float(latido)
    tolerancia = max(300, int(cfg.get("poll_seconds", 60)) * 5)
    if edad > tolerancia:
        cuando = datetime.fromtimestamp(float(latido), tz=timezone.utc)
        return Hallazgo("alert", "bot_caido",
                        f"El bot no da señales hace {int(edad // 60)} minutos.",
                        f"Último latido: {cuando:%Y-%m-%d %H:%M} UTC. "
                        f"Si tenías una posición abierta, revisá que el stop siga puesto "
                        f"en Binance.")
    return Hallazgo("ok", "latido", f"Bot activo (último latido hace {int(edad)}s).")


def revisar_freno(state):
    if state.get("halted"):
        return Hallazgo("alert", "frenado", "El bot está FRENADO por gestión de riesgo.",
                        f"Motivo: {state.get('halt_reason') or '(sin registrar)'}\n"
                        f"No va a abrir posiciones nuevas hasta que lo reanudes.")
    return None


def revisar_posicion_desprotegida(state, cfg):
    qty = float(state.get("qty") or 0.0)
    if qty <= 0:
        return None
    if not cfg.get("stop_on_exchange"):
        return Hallazgo("warn", "sin_stop_exchange",
                        "Hay una posición abierta y el stop no está en el exchange.",
                        "Sólo está protegida mientras el bot corra. Activá "
                        "'stop_on_exchange' en la configuración.")
    if not state.get("stop_order_id"):
        return Hallazgo("alert", "posicion_desprotegida",
                        "Hay una posición abierta SIN stop puesto en Binance.",
                        f"Cantidad: {qty}. Si el bot se cae ahora, la posición queda "
                        f"sin ninguna protección.")
    return Hallazgo("ok", "posicion_protegida",
                    f"Posición abierta con stop en Binance @ {state.get('stop_price')}.")


def revisar_drawdown(state, cfg):
    capital = float(cfg.get("usdt_amount") or 0.0)
    pico = float(state.get("peak_equity") or capital)
    equity = capital + float(state.get("realized_pnl") or 0.0)
    if pico <= 0:
        return None
    caida = (pico - equity) / pico
    tope = float(cfg.get("max_drawdown_pct") or 0.0)
    if tope > 0 and caida >= tope * 0.75:
        nivel = "alert" if caida >= tope else "warn"
        return Hallazgo(nivel, "drawdown",
                        f"Drawdown del {caida * 100:.1f}% desde el máximo.",
                        f"Tope configurado: {tope * 100:.1f}%. "
                        f"Capital: {equity:.2f} / máximo {pico:.2f} USDT.")
    if caida > 0:
        return Hallazgo("ok", "drawdown", f"Drawdown actual: {caida * 100:.1f}%.")
    return None


def revisar_perdida_diaria(state, cfg):
    tope_pct = float(cfg.get("max_daily_loss_pct") or 0.0)
    if tope_pct <= 0:
        return None
    tope = abs(float(cfg.get("usdt_amount") or 0.0) * tope_pct)
    dia_pnl = float(state.get("day_pnl") or 0.0)
    if tope > 0 and dia_pnl <= -tope * 0.75:
        return Hallazgo("warn", "perdida_diaria",
                        f"Pérdida del día: {dia_pnl:.2f} USDT.",
                        f"El bot se frena en -{tope:.2f} USDT.")
    return None


def revisar_baseline(baseline, cfg):
    """La línea base tiene que describir lo que el bot está corriendo.

    Si se generó con otros parámetros —o con walk-forward, que optimiza unos
    distintos en cada ventana— las expectativas de frecuencia y aciertos no
    aplican, y la comparación dispara divergencias falsas.
    """
    if not baseline:
        return None

    desajustes = []
    for clave in ("symbol", "interval"):
        if baseline.get(clave) and baseline[clave] != cfg.get(clave):
            desajustes.append(f"{clave}: base={baseline[clave]}  bot={cfg.get(clave)}")

    params = dict(baseline.get("params") or {})
    # Las líneas base viejas no guardaban la estrategia: sólo existía ma_cross.
    params.setdefault("estrategia", "ma_cross")
    es_tendencia = cfg.get("estrategia") == "tendencia"
    propias = (f"--estrategia tendencia --param periodo={cfg.get('tendencia_periodo')}"
               if es_tendencia else
               f"--ma-fast {cfg.get('ma_fast')} --ma-slow {cfg.get('ma_slow')}")
    sugerencia = (
        f"  python backtest.py --symbol {cfg.get('symbol')} "
        f"--interval {cfg.get('interval')} {propias} "
        f"--trailing-stop {cfg.get('trailing_stop')} "
        f"--days 730 --guardar-baseline")

    if params.get("walk_forward"):
        return Hallazgo(
            "warn", "baseline_walkforward",
            "La línea base viene de un walk-forward: sus parámetros no son los del bot.",
            "El walk-forward optimiza parámetros distintos en cada ventana, así que la\n"
            "frecuencia y los aciertos esperados no describen lo que el bot corre.\n"
            "Sirve para saber si la estrategia tiene ventaja, no para comparar en vivo.\n"
            "Para comparar, generá la base con los mismos parámetros:\n" + sugerencia)

    actuales = {"estrategia": "ma_cross", **cfg}
    for clave in ("estrategia", "ma_fast", "ma_slow", "tendencia_periodo", "trailing_stop"):
        if clave in params and params[clave] != actuales.get(clave):
            desajustes.append(f"{clave}: base={params[clave]}  bot={actuales.get(clave)}")

    if desajustes:
        return Hallazgo(
            "warn", "baseline_desalineada",
            "La línea base no coincide con lo que el bot está corriendo.",
            "\n".join("  " + d for d in desajustes) +
            "\nRegenerala o la comparación no significa nada:\n" + sugerencia)

    return Hallazgo("ok", "baseline", "La línea base coincide con la configuración.")


def revisar_divergencia(trades, baseline, cfg):
    """Compara el rendimiento real contra lo que predijo el backtest.

    Es el chequeo más útil: si en vivo no se parece al backtest, o el backtest
    mentía, o hay un problema de ejecución (fills peores, slippage real mayor,
    un bug), o el mercado cambió de régimen.
    """
    hallazgos = []
    if not baseline:
        return [Hallazgo("info", "sin_baseline",
                         "No hay línea base del backtest para comparar.",
                         "Generala con los mismos parámetros del bot (ver Readme), "
                         "usando  python backtest.py ... --guardar-baseline")]

    n = len(trades)
    if n < MIN_TRADES_DIVERGENCIA:
        return [Hallazgo("info", "pocas_operaciones",
                         f"Sólo {n} operaciones cerradas en vivo.",
                         f"Hacen falta {MIN_TRADES_DIVERGENCIA} para que la comparación "
                         f"contra el backtest signifique algo. Con menos, cualquier "
                         f"diferencia es ruido.")]

    m = compute_metrics(trades, float(cfg.get("usdt_amount") or 0.0))

    # --- Tasa de aciertos ---
    z = _z_proporcion(m["n_wins"], n, float(baseline.get("win_rate") or 0.0))
    if z is not None:
        nivel = _nivel_por_z(z)
        if nivel != "ok":
            hallazgos.append(Hallazgo(
                nivel, "divergencia_aciertos",
                f"La tasa de aciertos se aparta del backtest ({z:+.1f} desvíos).",
                f"En vivo: {m['win_rate'] * 100:.1f}%  |  "
                f"backtest: {float(baseline['win_rate']) * 100:.1f}%  (n={n})"))

    # --- Resultado medio por operación ---
    z = _z_media(m["mean_pnl_pct"], n,
                 float(baseline.get("mean_pnl_pct") or 0.0),
                 float(baseline.get("stdev_pnl_pct") or 0.0))
    if z is not None:
        nivel = _nivel_por_z(z)
        if nivel != "ok":
            hallazgos.append(Hallazgo(
                nivel, "divergencia_resultado",
                f"El resultado medio por operación se aparta del backtest "
                f"({z:+.1f} desvíos).",
                f"En vivo: {m['mean_pnl_pct'] * 100:+.3f}% por operación  |  "
                f"backtest: {float(baseline['mean_pnl_pct']) * 100:+.3f}%  (n={n})\n"
                f"Si es peor, suele ser slippage real mayor al modelado o fills malos."))

    # --- Frecuencia de operaciones ---
    esperadas = float(baseline.get("trades_por_dia") or 0.0)
    primera = _fecha(trades[0].entry_time)
    ultima = _fecha(trades[-1].exit_time)
    if esperadas > 0 and primera and ultima:
        dias = max((ultima - primera).total_seconds() / 86400.0, 1e-9)
        observadas = n / dias
        if observadas < esperadas * 0.4 or observadas > esperadas * 2.5:
            hallazgos.append(Hallazgo(
                "warn", "divergencia_frecuencia",
                "El bot opera con una frecuencia muy distinta a la del backtest.",
                f"En vivo: {observadas:.2f} operaciones/día  |  "
                f"backtest: {esperadas:.2f}/día\n"
                f"Revisá que el símbolo, el intervalo y las medias sean los mismos "
                f"con los que se generó la línea base."))

    if not hallazgos:
        hallazgos.append(Hallazgo(
            "ok", "sin_divergencia",
            f"El rendimiento en vivo es compatible con el backtest ({n} operaciones).",
            f"Aciertos {m['win_rate'] * 100:.1f}% vs {float(baseline['win_rate']) * 100:.1f}% "
            f"esperado."))
    return hallazgos


# -------------------------------------------------------------------- ejecución

def revisar(cfg=None, baseline_path=BASELINE_POR_DEFECTO, ahora=None):
    """Corre todos los chequeos. Devuelve (hallazgos, informe)."""
    # Con el entorno aplicado: el token de Telegram vive en el .env, y sin
    # leerlo el monitor se queda mudo justo cuando hace falta que avise.
    cfg = cfg if cfg is not None else load_config()
    ahora = ahora if ahora is not None else time.time()

    state = _cargar_json(state_file(cfg)) or {}
    baseline = _cargar_json(baseline_path)
    # El archivo depende del modo: testnet y real no se mezclan.
    archivo = trades_file(cfg)
    filas = read_trades(archivo)

    from analisis import cargar_trades
    trades, abierta = cargar_trades(archivo)

    hallazgos = []
    for chequeo in (revisar_latido(state, cfg, ahora),
                    revisar_freno(state),
                    revisar_posicion_desprotegida(state, cfg),
                    revisar_drawdown(state, cfg),
                    revisar_perdida_diaria(state, cfg),
                    revisar_baseline(baseline, cfg)):
        if chequeo:
            hallazgos.append(chequeo)
    hallazgos.extend(revisar_divergencia(trades, baseline, cfg))

    m = compute_metrics(trades, float(cfg.get("usdt_amount") or 0.0))
    # Informe estructurado: es lo que consumiría una capa de resumen con IA.
    informe = {
        "momento": datetime.fromtimestamp(ahora, tz=timezone.utc).isoformat(),
        "symbol": cfg.get("symbol"),
        "archivo_trades": archivo,
        "interval": cfg.get("interval"),
        "testnet": cfg.get("testnet"),
        "modo": modo(cfg),
        "posicion_abierta": float(state.get("qty") or 0.0) > 0,
        "frenado": bool(state.get("halted")),
        "motivo_freno": state.get("halt_reason") or "",
        "operaciones_cerradas": m["n_trades"],
        "pnl_total": m["total_pnl"],
        "comisiones": m["total_fees"],
        "tasa_aciertos": m["win_rate"],
        "profit_factor": (None if m["profit_factor"] == float("inf")
                          else m["profit_factor"]),
        "drawdown_max_pct": m["max_drawdown_pct"],
        "filas_csv": len(filas),
        "compra_sin_cerrar": bool(abierta),
        "baseline": baseline,
        "hallazgos": [{"nivel": h.nivel, "clave": h.clave,
                       "titulo": h.titulo, "detalle": h.detalle} for h in hallazgos],
    }
    return hallazgos, informe


def formatear(hallazgos, informe):
    orden = {"alert": 0, "warn": 1, "info": 2, "ok": 3}
    iconos = {"alert": "[!]", "warn": "[~]", "info": "[i]", "ok": "[ok]"}
    lineas = [f"=== Monitor  {informe['momento'][:19]} UTC ===",
              f"{informe['symbol']} {informe['interval']}  "
              f"{informe['modo'].upper()}  |  "
              f"{informe['operaciones_cerradas']} operaciones  |  "
              f"PnL {informe['pnl_total']:+.2f} USDT",
              ""]
    for h in sorted(hallazgos, key=lambda x: orden.get(x.nivel, 9)):
        lineas.append(f"{iconos.get(h.nivel, '   ')} {h.titulo}")
        if h.detalle:
            for l in h.detalle.splitlines():
                lineas.append(f"      {l}")
    return "\n".join(lineas)


def notificar(hallazgos, notifier, cooldown=3600):
    """Manda a Telegram sólo lo que merece interrumpirte."""
    enviados = 0
    for h in hallazgos:
        if h.nivel not in ("alert", "warn"):
            continue
        if notifier.send(h.texto(), clave=h.clave, nivel=h.nivel, cooldown=cooldown):
            enviados += 1
    return enviados


def _configurar_consola():
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    p = argparse.ArgumentParser(description="Monitor del bot de trading")
    p.add_argument("--watch", action="store_true", help="revisar en bucle")
    p.add_argument("--simulado", metavar="PAR",
                   help="vigilar la simulación de ese par (ej. BTCUSDT)")
    p.add_argument("--cada", type=int, default=300, help="segundos entre revisiones")
    p.add_argument("--baseline", default=BASELINE_POR_DEFECTO)
    p.add_argument("--sin-alertas", action="store_true", help="no mandar a Telegram")
    p.add_argument("--cooldown", type=int, default=3600,
                   help="segundos mínimos entre repeticiones de la misma alerta")
    p.add_argument("--json", action="store_true", help="imprimir el informe en JSON")
    args = p.parse_args(argv)

    # load_config() y no load_config(aplicar_entorno=False): el token de
    # Telegram está en el .env. Sin esto el monitor imprime pero nunca alerta,
    # que es exactamente lo contrario de para lo que existe.
    cfg = load_config()
    if args.simulado:
        cfg = config_simulacion(cfg, args.simulado.upper())
        if args.baseline == BASELINE_POR_DEFECTO:
            args.baseline = os.path.join("data", f"baseline_sim_{cfg['symbol']}.json")
    notifier = Notifier(cfg)
    if not args.sin_alertas and not notifier.configurado:
        print("Aviso: Telegram no está configurado; los hallazgos sólo se imprimen.\n"
              "       Configurá notify_telegram_token y notify_telegram_chat_id.\n")

    while True:
        hallazgos, informe = revisar(cfg, args.baseline)
        if args.json:
            print(json.dumps(informe, indent=2, ensure_ascii=False, default=str))
        else:
            print(formatear(hallazgos, informe))
        if not args.sin_alertas:
            enviados = notificar(hallazgos, notifier, args.cooldown)
            if enviados:
                print(f"\n({enviados} alerta/s enviada/s)")
        if not args.watch:
            criticos = [h for h in hallazgos if h.nivel == "alert"]
            return 1 if criticos else 0
        try:
            time.sleep(args.cada)
        except KeyboardInterrupt:
            print("\nMonitor detenido.")
            return 0
        print()


if __name__ == "__main__":
    _configurar_consola()
    sys.exit(main())
