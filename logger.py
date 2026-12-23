# logger.py
"""Registro de operaciones en CSV.

El archivo se resuelve en cada llamada (no al importar) para que funcione aunque
las variables de entorno se carguen después, que era el motivo por el que
LOG_FILE nunca se aplicaba.
"""
import csv
import os
from datetime import datetime, timezone

CABECERA = ["timestamp", "action", "symbol", "price", "quantity",
            "cost", "revenue", "pnl", "fee", "fee_asset", "reason"]

CABECERA_VIEJA = ["timestamp", "action", "symbol", "price", "quantity",
                  "cost", "revenue", "pnl"]


_ruta_activa = None


def set_log_file(ruta):
    """Fija el archivo de operaciones para esta ejecución.

    El bot la usa para separar testnet de real. Tiene prioridad sobre LOG_FILE."""
    global _ruta_activa
    _ruta_activa = ruta or None


def log_file():
    return _ruta_activa or os.getenv("LOG_FILE", "trades.csv")


def _preparar(ruta):
    """Crea el CSV si no existe, o lo migra si tiene la cabecera vieja."""
    if not os.path.isfile(ruta):
        with open(ruta, mode='w', newline='', encoding='utf-8') as f:
            csv.writer(f).writerow(CABECERA)
        return

    with open(ruta, newline='', encoding='utf-8') as f:
        filas = list(csv.reader(f))

    if not filas:
        with open(ruta, mode='w', newline='', encoding='utf-8') as f:
            csv.writer(f).writerow(CABECERA)
        return

    if filas[0] == CABECERA:
        return

    if filas[0] == CABECERA_VIEJA:
        faltan = len(CABECERA) - len(CABECERA_VIEJA)
        migradas = [CABECERA] + [fila + [""] * faltan for fila in filas[1:] if fila]
        tmp = ruta + ".tmp"
        with open(tmp, mode='w', newline='', encoding='utf-8') as f:
            csv.writer(f).writerows(migradas)
        os.replace(tmp, ruta)


def _celda(valor):
    """None se escribe vacío; 0.0 se escribe como cero, no como celda vacía.

    El código anterior usaba `valor or ""`, que convertía un PnL de exactamente
    cero en celda vacía y rompía el análisis.

    Los números van en formato fijo y no con `repr`: así un PnL chico se lee
    como -0.0000019000 y no como -1.8999999991109462e-06, que en una planilla
    es indescifrable."""
    if valor is None:
        return ""
    if isinstance(valor, float):
        return f"{valor:.10f}"
    return valor


def log_trade(action, symbol, price, quantity, cost=None, revenue=None, pnl=None,
              fee=None, fee_asset=None, reason=None, ruta=None):
    # `ruta` explícita: permite varios bots simulados en un mismo proceso.
    ruta = ruta or log_file()
    _preparar(ruta)
    ts = datetime.now(timezone.utc).isoformat()
    with open(ruta, mode='a', newline='', encoding='utf-8') as f:
        csv.writer(f).writerow([
            ts, action, symbol, _celda(price), _celda(quantity),
            _celda(cost), _celda(revenue), _celda(pnl),
            _celda(fee), _celda(fee_asset), _celda(reason),
        ])


def read_trades(ruta=None):
    """Devuelve las filas del CSV como diccionarios, tolerando la cabecera vieja."""
    ruta = ruta or log_file()
    if not os.path.isfile(ruta):
        return []
    with open(ruta, newline='', encoding='utf-8') as f:
        return [fila for fila in csv.DictReader(f) if fila.get("action")]
