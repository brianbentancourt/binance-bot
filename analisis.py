# analisis.py
"""Análisis del rendimiento real, con las mismas métricas que el backtester.

Compararlos es la única forma de saber si el backtest describía la realidad.
"""
from logger import read_trades
from metrics import Trade, compute_metrics, format_metrics

BINANCE_YELLOW = "#F0B90B"
DARK_BG = "#2B2B2B"
DARK_TEXT = "#EAECEE"


def _num(fila, clave, defecto=0.0):
    valor = (fila.get(clave) or "").strip()
    if not valor:
        return defecto
    try:
        return float(valor)
    except ValueError:
        return defecto


def cargar_trades(archivo_csv=None):
    """Empareja las filas del CSV en operaciones cerradas.

    Empareja por secuencia real (una compra abierta espera su venta) en lugar de
    asumir que las filas alternan de a pares: una compra sin venta al final, o
    una fila suelta, ya no desalinean todo lo demás.
    """
    filas = read_trades(archivo_csv)
    trades = []
    abierta = None

    for fila in filas:
        accion = (fila.get("action") or "").upper()
        if accion == "BUY":
            abierta = fila
        elif accion == "SELL" and abierta is not None:
            precio_compra = _num(abierta, "price")
            cost = _num(abierta, "cost")
            revenue = _num(fila, "revenue")
            qty = _num(fila, "quantity") or _num(abierta, "quantity")

            # La comisión de compra se cobró en el activo base: se pasa a USDT
            # con el precio de compra. La de venta ya viene en USDT.
            fee_compra = _num(abierta, "fee") * precio_compra
            fee_venta = _num(fila, "fee")

            if revenue <= 0:  # filas viejas sin la columna revenue
                revenue = _num(fila, "price") * qty

            trades.append(Trade(
                entry_time=abierta.get("timestamp"),
                exit_time=fila.get("timestamp"),
                entry_price=precio_compra,
                exit_price=_num(fila, "price"),
                qty=qty,
                cost=cost,
                revenue=revenue,
                fees=fee_compra + fee_venta,
                reason=(fila.get("reason") or "").strip(),
            ))
            abierta = None

    return trades, abierta


def analizar_trades_para_gui(archivo_csv='trades.csv', dark_mode=False, capital_inicial=0.0):
    """Devuelve (figura, resumen) con las métricas de las operaciones reales."""
    try:
        trades, abierta = cargar_trades(archivo_csv)
    except FileNotFoundError:
        return None, f"Error: No se encontró el archivo '{archivo_csv}'."
    except Exception as e:
        return None, f"Error al leer '{archivo_csv}': {e}"

    if not trades:
        msg = "No se encontraron operaciones cerradas (pares de compra/venta)."
        if abierta:
            msg += "\nHay una compra abierta todavía sin vender."
        return None, msg

    m = compute_metrics(trades, capital_inicial)
    resumen = [format_metrics(m, "Rendimiento real")]

    motivos = {}
    for t in trades:
        clave = t.reason or "(sin registrar)"
        motivos[clave] = motivos.get(clave, 0) + 1
    if motivos:
        resumen.append("\nMotivos de salida:")
        for motivo, cuenta in sorted(motivos.items(), key=lambda x: -x[1]):
            resumen.append(f"  {motivo:24s} {cuenta:4d}  ({cuenta / len(trades) * 100:.1f}%)")

    if abierta:
        resumen.append(f"\nPosición abierta sin cerrar desde {abierta.get('timestamp')}.")

    fig = _graficar(trades, m, dark_mode)
    return fig, "\n".join(resumen)


def _graficar(trades, m, dark_mode):
    """Curva de capital arriba y drawdown abajo: el drawdown es lo que decide
    si una estrategia es operable en la práctica."""
    # matplotlib se importa acá y no arriba: parsear el CSV no debería
    # depender de la librería de gráficos.
    import matplotlib.pyplot as plt
    import matplotlib.ticker as mticker

    if dark_mode:
        plt.style.use('dark_background')
        fig, (ax, ax_dd) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                        gridspec_kw={'height_ratios': [3, 1]},
                                        facecolor=DARK_BG)
        ax.set_facecolor("#1C1C1C")
        ax_dd.set_facecolor("#1C1C1C")
        main_color, text_color = BINANCE_YELLOW, DARK_TEXT
        pos_color, neg_color, grid_color = '#2E7D32', '#C62828', '#424242'
    else:
        plt.style.use('ggplot')
        fig, (ax, ax_dd) = plt.subplots(2, 1, figsize=(12, 8), sharex=True,
                                        gridspec_kw={'height_ratios': [3, 1]})
        main_color, text_color = 'royalblue', 'black'
        pos_color, neg_color, grid_color = 'green', 'red', None

    curva = m["equity_curve"]
    x = list(range(len(curva)))

    ax.plot(x, curva, marker='o', markersize=3, linestyle='-',
            color=main_color, label='Capital acumulado')
    base = curva[0]
    ax.fill_between(x, curva, base, where=[c >= base for c in curva],
                    facecolor=pos_color, alpha=0.4, interpolate=True)
    ax.fill_between(x, curva, base, where=[c < base for c in curva],
                    facecolor=neg_color, alpha=0.4, interpolate=True)
    ax.axhline(base, color=text_color, linewidth=0.8, linestyle='--', alpha=0.7)

    pf = "inf" if m["profit_factor"] == float("inf") else f"{m['profit_factor']:.2f}"
    ax.set_title(f"PnL {m['total_pnl']:+.2f} USDT   |   Aciertos "
                 f"{m['win_rate'] * 100:.0f}%   |   Profit factor {pf}   |   "
                 f"Drawdown máx {m['max_drawdown_pct'] * 100:.1f}%",
                 fontsize=13, color=text_color)
    ax.set_ylabel('Capital (USDT)', fontsize=11, color=text_color)
    ax.legend(labelcolor=text_color)

    # Drawdown: distancia al máximo anterior, en porcentaje.
    pico = curva[0]
    dd = []
    for c in curva:
        pico = max(pico, c)
        dd.append(-((pico - c) / pico * 100) if pico > 0 else 0.0)
    ax_dd.fill_between(x, dd, 0, facecolor=neg_color, alpha=0.6)
    ax_dd.set_ylabel('Drawdown (%)', fontsize=10, color=text_color)
    ax_dd.set_xlabel('Operación cerrada', fontsize=11, color=text_color)

    for eje in (ax, ax_dd):
        eje.tick_params(axis='x', colors=text_color)
        eje.tick_params(axis='y', colors=text_color)
        for lado in ('bottom', 'top', 'right', 'left'):
            eje.spines[lado].set_color(text_color)
        if grid_color:
            eje.grid(color=grid_color)

    ax.yaxis.set_major_formatter(mticker.FormatStrFormatter('$%1.2f'))
    ax_dd.yaxis.set_major_formatter(mticker.FormatStrFormatter('%1.0f%%'))
    fig.tight_layout()
    return fig


def analizar_trades(archivo_csv='trades.csv'):
    """Función de consola: muestra el resumen y el gráfico."""
    fig, resumen = analizar_trades_para_gui(archivo_csv, dark_mode=False)
    print(resumen)
    if fig:
        import matplotlib.pyplot as plt
        plt.show()


if __name__ == "__main__":
    analizar_trades()
