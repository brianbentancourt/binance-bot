# edge.py
"""¿La señal de entrada predice algo, o no?

Es la pregunta que hay que responder ANTES de armar una estrategia alrededor de
una señal. Un backtest mezcla tres cosas: la señal, la salida y los costos. Si
da mal, no sabés cuál de las tres falla. Esto aísla la primera.

El método: mira el retorno de las N velas SIGUIENTES a cada señal de compra y lo
compara con el retorno de una vela cualquiera. Si son iguales, la señal no
aporta información y no hay nada que optimizar: cambiar el stop o la
temporalidad sólo reparte de otra forma un cero.

    python edge.py --symbol BTCUSDT --interval 1h --days 730
    python edge.py --interval 4h --ma-fast 20 --ma-slow 100
"""
import argparse
import sys

import numpy as np

from backtest import descargar_klines
from strategy import ESTRATEGIAS, crear, parse_params

HORIZONTES = (1, 3, 5, 10, 20, 50)


def _t(fila):
    """El t corregido por solapamiento. Es el que vale."""
    return fila.get("t_ajustado", fila["t"])


def _stats(valores):
    if len(valores) < 2:
        return 0.0, 0.0, 0.0
    media = float(np.mean(valores))
    desvio = float(np.std(valores, ddof=1))
    pos = float(np.mean(np.asarray(valores) > 0))
    return media, desvio, pos


def analizar(candles, strategy, horizontes=HORIZONTES):
    """Compara el retorno posterior a una señal contra el de cualquier vela."""
    cierres = candles.close
    compras, _ = strategy.signals(cierres)
    idx_senal = np.flatnonzero(compras)

    # Distancia media entre señales. Si el horizonte es más largo que esa
    # distancia, las ventanas de retorno se pisan y las observaciones dejan de
    # ser independientes: el t sale inflado y una señal de ruido puede parecer
    # significativa. Se corrige dividiendo por la raíz del solapamiento.
    espaciado = (float(np.mean(np.diff(idx_senal)))
                 if idx_senal.size > 1 else float("inf"))

    filas = []
    for h in horizontes:
        # Retorno de la vela i a la i+h. Sin mirar el futuro: la señal de i se
        # conoce al cierre de i, y se mide desde ese mismo cierre.
        validos = np.arange(len(cierres) - h)
        fwd = cierres[validos + h] / cierres[validos] - 1.0

        senal = idx_senal[idx_senal < len(cierres) - h]
        if senal.size < 5:
            continue
        r_senal = cierres[senal + h] / cierres[senal] - 1.0

        m_s, sd_s, pos_s = _stats(r_senal)
        m_b, sd_b, pos_b = _stats(fwd)

        # Cuántos errores estándar separa la media tras la señal de la media
        # general. Con |t| < 2 no hay nada distinguible del ruido.
        err = sd_s / np.sqrt(senal.size) if sd_s > 0 else 0.0
        t = (m_s - m_b) / err if err > 0 else 0.0

        solape = max(1.0, h / espaciado) if espaciado > 0 else 1.0
        t_ajustado = float(t) / np.sqrt(solape)

        filas.append({
            "h": h, "n": int(senal.size),
            "media_senal": m_s, "media_base": m_b,
            "ventaja": m_s - m_b, "pos_senal": pos_s, "pos_base": pos_b,
            "t": float(t), "t_ajustado": float(t_ajustado),
            "solape": float(solape),
        })
    return filas, int(idx_senal.size)


def formatear(filas, n_senales, costo_ida_vuelta):
    if not filas:
        return "No hubo suficientes señales para medir nada."

    lineas = [
        f"Señales de compra encontradas: {n_senales}",
        "",
        "Retorno medio de las H velas siguientes a una señal, contra el de una",
        "vela cualquiera. 'ventaja' es la diferencia: eso es lo que aporta la señal.",
        "",
        f"{'H':>4} {'n':>6} {'tras señal':>12} {'base':>12} {'ventaja':>12} "
        f"{'aciertos':>9} {'t':>7} {'t corr':>7}",
        "-" * 76,
    ]
    for f in filas:
        lineas.append(
            f"{f['h']:>4} {f['n']:>6} {f['media_senal'] * 100:>11.3f}% "
            f"{f['media_base'] * 100:>11.3f}% {f['ventaja'] * 100:>11.3f}% "
            f"{f['pos_senal'] * 100:>8.1f}% {f['t']:>7.2f} {_t(f):>7.2f}")

    lineas += ["", f"Costo de operar (ida y vuelta): {costo_ida_vuelta * 100:.2f}%", ""]

    # Sólo cuentan como evidencia los horizontes significativos. Un t de 0.3
    # con la ventaja más alta sigue siendo ruido, y presentarlo como "hay algo
    # de señal" es engañarse.
    positivas = [f for f in filas if _t(f) >= 2.0 and f["ventaja"] > 0]
    negativas = [f for f in filas if _t(f) <= -2.0 and f["ventaja"] < 0]

    if positivas:
        mejor = max(positivas, key=lambda f: f["ventaja"])
        if mejor["ventaja"] > costo_ida_vuelta:
            lineas += [
                f"VEREDICTO: ventaja medible y suficiente en H={mejor['h']} "
                f"(t = {_t(mejor):+.2f}).",
                f"  Ventaja {mejor['ventaja'] * 100:.3f}% contra un costo de "
                f"{costo_ida_vuelta * 100:.2f}%.",
                "",
                "  Vale la pena construir una estrategia alrededor. Validala igual",
                "  con backtest.py --walk-forward antes de creerle.",
            ]
        else:
            lineas += [
                f"VEREDICTO: la señal predice algo en H={mejor['h']} "
                f"(t = {_t(mejor):+.2f}), pero no alcanza.",
                f"  Ventaja {mejor['ventaja'] * 100:.3f}%, costo "
                f"{costo_ida_vuelta * 100:.2f}%. Operar se come la ventaja.",
                "",
                "  Habría que operar menos seguido (temporalidad mayor) o filtrar",
                "  las señales para quedarse sólo con las mejores.",
            ]
    elif negativas:
        peor = min(negativas, key=lambda f: f["ventaja"])
        lineas += [
            f"VEREDICTO: la señal va AL REVÉS. Lo único significativo es negativo.",
            f"  En H={peor['h']} el retorno tras una señal de COMPRA es "
            f"{peor['ventaja'] * 100:.3f}% PEOR",
            f"  que el de un momento cualquiera (t = {_t(peor):+.2f}).",
            "",
            "  Comprar cuando esta señal se activa es peor que comprar al azar.",
            "  Ningún ajuste de parámetros arregla eso: habría que invertir la",
            "  señal (y volver a medirla) o usar otra distinta.",
        ]
    else:
        lineas += [
            "VEREDICTO: la señal no se distingue del ruido.",
            "  Ningún horizonte llega a |t| >= 2. El retorno después de una señal es",
            "  estadísticamente igual al de cualquier otro momento.",
            "",
            "  Consecuencia: no hay nada que optimizar. Ajustar el stop, la",
            "  temporalidad o el tamaño sólo reparte de otra forma una ventaja de",
            "  cero, y las comisiones la vuelven negativa. Hace falta OTRA señal,",
            "  no otros parámetros para ésta.",
        ]

    lineas += [
        "",
        "Advertencia: se probaron varios horizontes sobre un solo par y un solo",
        "periodo. Con 6 pruebas, un |t| de 2 aparece por azar más seguido de lo que",
        "sugiere. Lo que da peso acá es la CONSISTENCIA del signo entre horizontes",
        "vecinos, no un t aislado.",
    ]
    return "\n".join(lineas)


def veredicto_corto(filas, costo):
    """Resume el veredicto en una palabra, con la fila que lo sostiene."""
    if not filas:
        return "sin datos", None
    positivas = [f for f in filas if _t(f) >= 2.0 and f["ventaja"] > 0]
    negativas = [f for f in filas if _t(f) <= -2.0 and f["ventaja"] < 0]
    if positivas:
        mejor = max(positivas, key=lambda f: f["ventaja"])
        return ("SIRVE" if mejor["ventaja"] > costo else "insuficiente"), mejor
    if negativas:
        return "INVERTIDA", min(negativas, key=lambda f: f["ventaja"])
    # sin nada significativo: se muestra el horizonte de mayor |t| como referencia
    return "ruido", max(filas, key=lambda f: abs(_t(f)))


def comparar(candles, costo, horizontes=HORIZONTES):
    """Mide todas las señales registradas sobre los mismos datos."""
    lineas = [
        f"{'estrategia':<12} {'señales':>8} {'H':>4} {'ventaja':>10} {'t':>7}  veredicto",
        "-" * 60,
    ]
    resultados = {}
    for nombre in sorted(ESTRATEGIAS):
        try:
            strat = crear(nombre)
        except ValueError as e:
            lineas.append(f"{nombre:<12} (no se pudo instanciar: {e})")
            continue
        filas, n = analizar(candles, strat, horizontes)
        etiqueta, fila = veredicto_corto(filas, costo)
        resultados[nombre] = (filas, n, etiqueta, fila)
        if fila is None:
            lineas.append(f"{nombre:<12} {n:>8}    -          -       -  {etiqueta}")
            continue
        lineas.append(
            f"{nombre:<12} {n:>8} {fila['h']:>4} {fila['ventaja'] * 100:>9.3f}% "
            f"{_t(fila):>7.2f}  {etiqueta}")

    lineas += [
        "",
        f"Costo de operar (ida y vuelta): {costo * 100:.2f}%",
        "",
        "Se muestra el horizonte que sostiene el veredicto: el de mayor ventaja",
        "entre los significativos, o el de mayor |t| si ninguno lo es.",
        "SIRVE = ventaja significativa y mayor que el costo.",
        "insuficiente = predice, pero la ventaja no paga las comisiones.",
        "INVERTIDA = comprar la señal es peor que comprar al azar.",
        "ruido = indistinguible del azar.",
    ]
    return "\n".join(lineas), resultados


def _configurar_consola():
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Mide si una señal de entrada predice algo")
    p.add_argument("--symbol", default="BTCUSDT")
    p.add_argument("--interval", default="1h")
    p.add_argument("--days", type=int, default=730)
    p.add_argument("--estrategia", default="ma_cross", choices=sorted(ESTRATEGIAS),
                   help="qué señal medir")
    p.add_argument("--param", action="append", default=[], metavar="CLAVE=VALOR",
                   help="parámetro de la estrategia; repetible")
    p.add_argument("--ma-fast", type=int, default=10, help="atajo para ma_cross")
    p.add_argument("--ma-slow", type=int, default=50, help="atajo para ma_cross")
    p.add_argument("--fee", type=float, default=0.001)
    p.add_argument("--slippage", type=float, default=0.0005)
    p.add_argument("--comparar", action="store_true",
                   help="medir todas las señales registradas de una vez")
    p.add_argument("--no-cache", action="store_true")
    args = p.parse_args(argv)

    candles = descargar_klines(args.symbol, args.interval, args.days,
                               usar_cache=not args.no_cache)
    costo = 2 * (args.fee + args.slippage)

    if args.comparar:
        texto, _ = comparar(candles, costo)
        print(f"\n=== {args.symbol} {args.interval} — todas las señales ===\n")
        print(texto)
        return 0

    params = parse_params(args.param)
    if args.estrategia == "ma_cross":
        params.setdefault("fast", args.ma_fast)
        params.setdefault("slow", args.ma_slow)
    strat = crear(args.estrategia, **params)
    filas, n = analizar(candles, strat)

    detalle = ", ".join(f"{k}={v}" for k, v in sorted(params.items()))
    print(f"\n=== {args.symbol} {args.interval}  {args.estrategia}({detalle}) ===\n")
    print(formatear(filas, n, costo))
    return 0


if __name__ == "__main__":
    _configurar_consola()
    sys.exit(main())
