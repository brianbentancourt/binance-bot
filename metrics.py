# metrics.py
"""Métricas de rendimiento de una serie de operaciones cerradas.

Lo usan el backtester (backtest.py) y el análisis de operaciones reales
(analisis.py) para que ambos midan exactamente lo mismo: si el backtest y la
operativa real no se calculan igual, compararlos no significa nada.
"""
from dataclasses import dataclass, field
from typing import Any, List


@dataclass
class Trade:
    """Una operación cerrada (compra + venta), ya neta de comisiones."""
    entry_time: Any = None
    exit_time: Any = None
    entry_price: float = 0.0
    exit_price: float = 0.0
    qty: float = 0.0
    cost: float = 0.0       # USDT desembolsados en la compra
    revenue: float = 0.0    # USDT recibidos en la venta, netos de comisión
    fees: float = 0.0       # comisiones totales pagadas, expresadas en USDT
    reason: str = ""        # por qué se cerró (trailing_stop, ma_cross, ...)

    @property
    def pnl(self) -> float:
        return self.revenue - self.cost

    @property
    def pnl_pct(self) -> float:
        return self.pnl / self.cost if self.cost else 0.0

    @property
    def is_win(self) -> bool:
        return self.pnl > 0


def _stdev(valores):
    n = len(valores)
    if n < 2:
        return 0.0
    media = sum(valores) / n
    var = sum((v - media) ** 2 for v in valores) / (n - 1)
    return var ** 0.5


def compute_metrics(trades: List[Trade], initial_equity: float = 0.0) -> dict:
    """Calcula las métricas que importan para decidir si una estrategia sirve.

    `initial_equity` sólo se usa para expresar el retorno y el drawdown en
    porcentaje. Si es 0 se informan en valor absoluto.
    """
    m = {
        "n_trades": len(trades),
        "n_wins": 0,
        "n_losses": 0,
        "win_rate": 0.0,
        "total_pnl": 0.0,
        "total_pnl_sin_comisiones": 0.0,
        "total_fees": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "profit_factor": 0.0,
        "avg_win": 0.0,
        "avg_loss": 0.0,
        "payoff_ratio": 0.0,
        "expectancy": 0.0,
        "mean_pnl_pct": 0.0,
        "stdev_pnl_pct": 0.0,
        "best_trade": 0.0,
        "worst_trade": 0.0,
        "max_consecutive_losses": 0,
        "max_drawdown": 0.0,
        "max_drawdown_pct": 0.0,
        "return_pct": 0.0,
        "retorno_sobre_volatilidad": 0.0,
        "initial_equity": initial_equity,
        "final_equity": initial_equity,
        "equity_curve": [],
    }
    if not trades:
        return m

    pnls = [t.pnl for t in trades]
    ganadoras = [p for p in pnls if p > 0]
    perdedoras = [p for p in pnls if p <= 0]

    m["n_wins"] = len(ganadoras)
    m["n_losses"] = len(perdedoras)
    m["win_rate"] = len(ganadoras) / len(trades)
    m["total_pnl"] = sum(pnls)
    m["total_fees"] = sum(t.fees for t in trades)
    # Cuánto habría dado la estrategia si operar fuese gratis: la diferencia
    # con total_pnl es exactamente lo que se lleva el exchange.
    m["total_pnl_sin_comisiones"] = m["total_pnl"] + m["total_fees"]
    m["gross_profit"] = sum(ganadoras)
    m["gross_loss"] = abs(sum(perdedoras))
    m["profit_factor"] = (m["gross_profit"] / m["gross_loss"]
                          if m["gross_loss"] > 0 else float("inf"))
    m["avg_win"] = (sum(ganadoras) / len(ganadoras)) if ganadoras else 0.0
    m["avg_loss"] = (sum(perdedoras) / len(perdedoras)) if perdedoras else 0.0
    m["payoff_ratio"] = (abs(m["avg_win"] / m["avg_loss"]) if m["avg_loss"] else 0.0)
    m["expectancy"] = m["total_pnl"] / len(trades)
    m["best_trade"] = max(pnls)
    m["worst_trade"] = min(pnls)

    # Racha perdedora más larga: lo que hay que aguantar sin apagar el bot.
    racha = peor_racha = 0
    for p in pnls:
        if p <= 0:
            racha += 1
            peor_racha = max(peor_racha, racha)
        else:
            racha = 0
    m["max_consecutive_losses"] = peor_racha

    # Curva de capital y drawdown máximo sobre operaciones cerradas.
    equity = initial_equity
    curva = [equity]
    pico = equity
    dd_max = 0.0
    dd_max_pct = 0.0
    for p in pnls:
        equity += p
        curva.append(equity)
        pico = max(pico, equity)
        dd = pico - equity
        if dd > dd_max:
            dd_max = dd
            dd_max_pct = (dd / pico) if pico > 0 else 0.0
    m["equity_curve"] = curva
    m["final_equity"] = equity
    m["max_drawdown"] = dd_max
    m["max_drawdown_pct"] = dd_max_pct
    if initial_equity > 0:
        m["return_pct"] = m["total_pnl"] / initial_equity

    # Retorno medio por operación dividido por su desviación: mide si la
    # ganancia viene de un método o de un par de golpes de suerte.
    # La media y el desvío se publican aparte porque el monitor los necesita
    # para comparar el rendimiento en vivo contra el del backtest.
    retornos = [t.pnl_pct for t in trades]
    desvio = _stdev(retornos)
    m["mean_pnl_pct"] = sum(retornos) / len(retornos)
    m["stdev_pnl_pct"] = desvio
    if desvio > 0:
        m["retorno_sobre_volatilidad"] = m["mean_pnl_pct"] / desvio

    return m


def format_metrics(m: dict, titulo: str = "Resultados") -> str:
    """Devuelve las métricas como texto legible."""
    if not m["n_trades"]:
        return f"--- {titulo} ---\nNo hay operaciones cerradas para analizar."

    def pct(x):
        return f"{x * 100:.2f}%"

    pf = "inf" if m["profit_factor"] == float("inf") else f"{m['profit_factor']:.2f}"
    lineas = [
        f"--- {titulo} ---",
        f"Operaciones cerradas : {m['n_trades']}  "
        f"({m['n_wins']} ganadoras / {m['n_losses']} perdedoras)",
        f"Aciertos             : {pct(m['win_rate'])}",
        "",
        f"PnL total            : {m['total_pnl']:+.2f} USDT",
        f"Comisiones pagadas   : {m['total_fees']:.2f} USDT",
        f"PnL si no hubiera    : {m['total_pnl_sin_comisiones']:+.2f} USDT  "
        f"<- lo que se lleva el exchange",
        "",
        f"Profit factor        : {pf}   (ganancia bruta / pérdida bruta; <1 pierde)",
        f"Expectativa/trade    : {m['expectancy']:+.2f} USDT",
        f"Ganancia media       : {m['avg_win']:+.2f} USDT",
        f"Pérdida media        : {m['avg_loss']:+.2f} USDT",
        f"Ratio ganancia/pérd. : {m['payoff_ratio']:.2f}",
        f"Mejor / peor trade   : {m['best_trade']:+.2f} / {m['worst_trade']:+.2f} USDT",
        "",
        f"Drawdown máximo      : {m['max_drawdown']:.2f} USDT ({pct(m['max_drawdown_pct'])})",
        f"Racha perdedora máx. : {m['max_consecutive_losses']} operaciones seguidas",
        f"Retorno / volatilidad: {m['retorno_sobre_volatilidad']:.2f}   "
        f"(por operación; cuanto más alto, más consistente)",
    ]
    if m["initial_equity"] > 0:
        lineas += [
            "",
            f"Capital inicial      : {m['initial_equity']:.2f} USDT",
            f"Capital final        : {m['final_equity']:.2f} USDT  ({pct(m['return_pct'])})",
        ]
    return "\n".join(lineas)
