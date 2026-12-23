# risk.py
"""Dimensionado de posición y frenos de riesgo.

Lo usan el bot en vivo y el backtester, para que el backtest refleje los mismos
límites que van a aplicarse con dinero real.
"""
import math
from datetime import datetime, timezone

# Modos de dimensionado
FIXED_FRACTION = "fixed_fraction"
RISK_BASED = "risk_based"


def floor_step(qty, step):
    """Trunca hacia abajo al múltiplo de `step`. Nunca redondea hacia arriba."""
    if step <= 0:
        return qty
    return math.floor(round(qty / step, 10)) * step


def position_notional(mode, capital, risk_pct, stop_pct, max_position_pct):
    """Devuelve cuántos USDT poner en la operación.

    - FIXED_FRACTION: `capital * risk_pct`. Es el comportamiento histórico del
      bot: `risk_pct` es en realidad el tamaño de la posición, no el riesgo.
    - RISK_BASED: se arriesga `capital * risk_pct` y se deduce el tamaño a
      partir de la distancia al stop, que es lo que significa "riesgo" de
      verdad. Queda topado por `capital * max_position_pct` porque con stops
      muy ajustados la fórmula pide posiciones enormes.
    """
    if capital <= 0 or risk_pct <= 0:
        return 0.0
    if mode == RISK_BASED:
        if stop_pct <= 0:
            return 0.0
        nominal = (capital * risk_pct) / stop_pct
        return min(nominal, capital * max_position_pct)
    return capital * risk_pct


def hoy_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class RiskManager:
    """Frenos que impiden que una racha mala o un bug se coman la cuenta."""

    def __init__(self, cfg):
        self.capital = float(cfg.get("usdt_amount", 0.0))
        self.max_daily_loss_pct = float(cfg.get("max_daily_loss_pct", 0.0))
        self.max_daily_trades = int(cfg.get("max_daily_trades", 0))
        self.max_consecutive_losses = int(cfg.get("max_consecutive_losses", 0))
        self.max_drawdown_pct = float(cfg.get("max_drawdown_pct", 0.0))

    # ------------------------------------------------------------------ días

    def rollover(self, state, hoy=None):
        """Reinicia los contadores diarios si cambió el día UTC.
        Devuelve True si hubo cambio de día."""
        hoy = hoy or hoy_utc()
        if state.get("day") == hoy:
            return False
        state["day"] = hoy
        state["day_pnl"] = 0.0
        state["day_trades"] = 0
        # Un frenazo por pérdida diaria se levanta solo al día siguiente.
        # Uno por drawdown o por racha es permanente hasta reset manual.
        if state.get("halt_reason", "").startswith("perdida_diaria"):
            state["halted"] = False
            state["halt_reason"] = ""
        return True

    # ---------------------------------------------------------------- frenos

    def can_open(self, state):
        """¿Se puede abrir una posición nueva? Devuelve (bool, motivo)."""
        if state.get("halted"):
            return False, state.get("halt_reason") or "bot detenido por riesgo"

        if self.max_daily_trades > 0 and state.get("day_trades", 0) >= self.max_daily_trades:
            return False, (f"límite de {self.max_daily_trades} operaciones por día alcanzado")

        if self.max_daily_loss_pct > 0:
            tope = -abs(self.capital * self.max_daily_loss_pct)
            if state.get("day_pnl", 0.0) <= tope:
                return False, (f"pérdida diaria {state['day_pnl']:.2f} USDT alcanzó el tope "
                               f"({tope:.2f})")
        return True, ""

    def register_trade(self, state, pnl, hoy=None):
        """Registra una operación cerrada y activa los frenos si corresponde.
        Devuelve el motivo de frenado, o "" si no se frenó nada.

        `hoy` permite al backtester usar la fecha de la vela en lugar del reloj."""
        self.rollover(state, hoy)
        state["day_pnl"] = state.get("day_pnl", 0.0) + pnl
        state["day_trades"] = state.get("day_trades", 0) + 1
        state["realized_pnl"] = state.get("realized_pnl", 0.0) + pnl

        if pnl <= 0:
            state["consecutive_losses"] = state.get("consecutive_losses", 0) + 1
        else:
            state["consecutive_losses"] = 0

        equity = self.capital + state["realized_pnl"]
        state["peak_equity"] = max(state.get("peak_equity", self.capital), equity)

        motivo = ""
        if self.max_daily_loss_pct > 0:
            tope = -abs(self.capital * self.max_daily_loss_pct)
            if state["day_pnl"] <= tope:
                motivo = (f"perdida_diaria: {state['day_pnl']:.2f} USDT en el día "
                          f"(tope {tope:.2f}). Se reanuda mañana.")

        if not motivo and self.max_consecutive_losses > 0:
            if state["consecutive_losses"] >= self.max_consecutive_losses:
                motivo = (f"racha: {state['consecutive_losses']} pérdidas seguidas "
                          f"(tope {self.max_consecutive_losses}). Requiere revisión manual.")

        if not motivo and self.max_drawdown_pct > 0 and state["peak_equity"] > 0:
            caida = (state["peak_equity"] - equity) / state["peak_equity"]
            if caida >= self.max_drawdown_pct:
                motivo = (f"drawdown: caída del {caida * 100:.1f}% desde el máximo "
                          f"(tope {self.max_drawdown_pct * 100:.1f}%). Requiere revisión manual.")

        if motivo:
            state["halted"] = True
            state["halt_reason"] = motivo
        return motivo
