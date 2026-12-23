# strategy.py
"""Estrategias de entrada y salida.

`signals()` es la única fuente de verdad: `should_buy()` y `should_sell()` la
usan sobre la última vela. Así el bot en vivo y el backtester no pueden
divergir, que es el error clásico que hace que un backtest no valga nada.
"""
import numpy as np
from numpy.lib.stride_tricks import sliding_window_view


def rolling_mean(valores, ventana):
    """Media móvil simple. Devuelve NaN donde no hay historia suficiente."""
    a = np.asarray(valores, dtype=float)
    salida = np.full(a.size, np.nan)
    if a.size < ventana or ventana <= 0:
        return salida
    acum = np.cumsum(np.insert(a, 0, 0.0))
    salida[ventana - 1:] = (acum[ventana:] - acum[:-ventana]) / ventana
    return salida


def _rolling(valores, ventana, fn):
    """Aplica `fn` sobre ventanas deslizantes. NaN donde no hay historia."""
    a = np.asarray(valores, dtype=float)
    salida = np.full(a.size, np.nan)
    if a.size < ventana or ventana <= 0:
        return salida
    salida[ventana - 1:] = fn(sliding_window_view(a, ventana))
    return salida


def rolling_std(valores, ventana):
    if ventana <= 1:
        return np.full(np.asarray(valores).size, np.nan)
    return _rolling(valores, ventana, lambda v: v.std(axis=1, ddof=1))


def rolling_max(valores, ventana):
    return _rolling(valores, ventana, lambda v: v.max(axis=1))


def rolling_min(valores, ventana):
    return _rolling(valores, ventana, lambda v: v.min(axis=1))


def _anterior(serie, relleno=np.nan):
    """Desplaza la serie una vela. Sirve para mirar sólo el pasado: comparar
    contra `serie` sin desplazar metería la vela actual en su propio indicador."""
    s = np.asarray(serie, dtype=float)
    previo = np.roll(s, 1)
    if s.size:
        previo[0] = relleno
    return previo


def _cruza_arriba(serie, nivel):
    """True en la vela donde la serie pasa de <= nivel a > nivel."""
    s = np.asarray(serie, dtype=float)
    n = np.asarray(nivel, dtype=float)
    if n.ndim == 0:
        n = np.full(s.size, float(n))
    valido = ~np.isnan(s) & ~np.isnan(n)
    ahora = valido & (s > n)
    antes_valido = _anterior(valido.astype(float), 0.0) > 0
    antes_arriba = _anterior(ahora.astype(float), 0.0) > 0
    return ahora & antes_valido & ~antes_arriba


def _cruza_abajo(serie, nivel):
    """True en la vela donde la serie pasa de >= nivel a < nivel."""
    s = np.asarray(serie, dtype=float)
    n = np.asarray(nivel, dtype=float)
    if n.ndim == 0:
        n = np.full(s.size, float(n))
    valido = ~np.isnan(s) & ~np.isnan(n)
    ahora = valido & (s < n)
    antes_valido = _anterior(valido.astype(float), 0.0) > 0
    antes_abajo = _anterior(ahora.astype(float), 0.0) > 0
    return ahora & antes_valido & ~antes_abajo


def rsi(closes, periodo=14):
    """RSI clásico con media simple de ganancias y pérdidas.

    Se usa media simple y no la suavizada de Wilder a propósito: es
    determinista, no depende del punto de arranque de la serie y por lo tanto
    da el mismo valor en el backtest y en vivo."""
    a = np.asarray(closes, dtype=float)
    if a.size < periodo + 1:
        return np.full(a.size, np.nan)
    delta = np.diff(a, prepend=a[0])
    delta[0] = 0.0
    ganancia = np.where(delta > 0, delta, 0.0)
    perdida = np.where(delta < 0, -delta, 0.0)
    mg = rolling_mean(ganancia, periodo)
    mp = rolling_mean(perdida, periodo)
    with np.errstate(divide='ignore', invalid='ignore'):
        rs = np.where(mp > 0, mg / mp, np.inf)
        valor = 100.0 - (100.0 / (1.0 + rs))
    valor[np.isnan(mg) | np.isnan(mp)] = np.nan
    return valor


class Strategy:
    # Cómo se registra en el CSV el motivo de la operación.
    nombre = "senal"
    # True si la salida es parte de la estrategia: el bot y el backtester venden
    # con la señal de venta aunque 'exit_on_cross' esté apagado.
    sale_por_senal = False

    def signals(self, closes):
        """Devuelve (compras, ventas) como arrays booleanos por vela."""
        raise NotImplementedError

    def should_buy(self, closes):
        compras, _ = self.signals(closes)
        return bool(compras[-1]) if compras.size else False

    def should_sell(self, closes):
        _, ventas = self.signals(closes)
        return bool(ventas[-1]) if ventas.size else False

    @property
    def min_candles(self):
        """Velas mínimas necesarias para que la estrategia diga algo."""
        return 2


class MovingAverageCrossover(Strategy):
    """Cruce de medias móviles: compra cuando la rápida cruza hacia arriba a la
    lenta, vende cuando la cruza hacia abajo."""

    nombre = "ma_cross"

    def __init__(self, fast: int = 10, slow: int = 50):
        fast, slow = int(fast), int(slow)
        if fast <= 0 or slow <= 0:
            raise ValueError("Los periodos de las medias deben ser positivos.")
        if fast >= slow:
            raise ValueError("La media rápida debe ser menor que la lenta.")
        self.fast, self.slow = fast, slow

    @property
    def min_candles(self):
        return self.slow + 1

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        if a.size < self.min_candles:
            vacio = np.zeros(a.size, dtype=bool)
            return vacio, vacio

        rapida = rolling_mean(a, self.fast)
        lenta = rolling_mean(a, self.slow)

        rapida_ant = np.roll(rapida, 1)
        lenta_ant = np.roll(lenta, 1)

        # Una vela sólo tiene señal si ella y la anterior tienen ambas medias.
        valida = ~np.isnan(rapida) & ~np.isnan(lenta)
        valida_ant = np.roll(valida, 1)
        valida_ant[0] = False
        util = valida & valida_ant

        compras = util & (rapida > lenta) & (rapida_ant <= lenta_ant)
        ventas = util & (rapida < lenta) & (rapida_ant >= lenta_ant)
        return compras, ventas


class ReversionMedia(Strategy):
    """Compra cuando el precio se aleja hacia abajo de su media.

    Es la familia opuesta al cruce de medias: en vez de entrar cuando el
    movimiento ya arrancó, entra cuando se estiró demasiado en contra.
    """

    def __init__(self, periodo: int = 50, umbral: float = 0.03):
        periodo, umbral = int(periodo), float(umbral)
        if periodo <= 1:
            raise ValueError("El periodo debe ser mayor que 1.")
        if not (0 < umbral < 1):
            raise ValueError("El umbral debe estar entre 0 y 1.")
        self.periodo, self.umbral = periodo, umbral

    @property
    def min_candles(self):
        return self.periodo + 1

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        if a.size < self.min_candles:
            vacio = np.zeros(a.size, dtype=bool)
            return vacio, vacio
        media = rolling_mean(a, self.periodo)
        compras = _cruza_abajo(a, media * (1 - self.umbral))
        ventas = _cruza_arriba(a, media)
        return compras, ventas


class RSIReversion(Strategy):
    """Compra cuando el RSI sale de sobreventa, vende cuando entra en sobrecompra."""

    def __init__(self, periodo: int = 14, bajo: float = 30.0, alto: float = 70.0):
        periodo, bajo, alto = int(periodo), float(bajo), float(alto)
        if periodo <= 1:
            raise ValueError("El periodo debe ser mayor que 1.")
        if not (0 < bajo < alto < 100):
            raise ValueError("Debe cumplirse 0 < bajo < alto < 100.")
        self.periodo, self.bajo, self.alto = periodo, bajo, alto

    @property
    def min_candles(self):
        return self.periodo + 2

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        if a.size < self.min_candles:
            vacio = np.zeros(a.size, dtype=bool)
            return vacio, vacio
        valor = rsi(a, self.periodo)
        return _cruza_arriba(valor, self.bajo), _cruza_arriba(valor, self.alto)


class ZScoreReversion(Strategy):
    """Igual que ReversionMedia pero normalizado por volatilidad.

    Un 3% de caída no significa lo mismo en un mercado tranquilo que en uno
    agitado; el z-score lo mide en desvíos en vez de en porcentaje fijo.
    """

    def __init__(self, periodo: int = 50, umbral: float = 2.0):
        periodo, umbral = int(periodo), float(umbral)
        if periodo <= 1:
            raise ValueError("El periodo debe ser mayor que 1.")
        if umbral <= 0:
            raise ValueError("El umbral debe ser positivo.")
        self.periodo, self.umbral = periodo, umbral

    @property
    def min_candles(self):
        return self.periodo + 1

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        if a.size < self.min_candles:
            vacio = np.zeros(a.size, dtype=bool)
            return vacio, vacio
        media = rolling_mean(a, self.periodo)
        desvio = rolling_std(a, self.periodo)
        with np.errstate(divide='ignore', invalid='ignore'):
            z = np.where(desvio > 0, (a - media) / desvio, np.nan)
        return _cruza_abajo(z, -self.umbral), _cruza_arriba(z, 0.0)


class DonchianBreakout(Strategy):
    """Compra cuando el precio supera el máximo de las N velas ANTERIORES.

    Es momentum como el cruce de medias, pero en otra escala: sirve para
    distinguir si el problema es el momentum en sí o cómo lo mide la media.
    """

    def __init__(self, periodo: int = 20, salida: int = 10):
        periodo, salida = int(periodo), int(salida)
        if periodo <= 1 or salida <= 1:
            raise ValueError("Los periodos deben ser mayores que 1.")
        self.periodo, self.salida = periodo, salida

    @property
    def min_candles(self):
        return max(self.periodo, self.salida) + 2

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        if a.size < self.min_candles:
            vacio = np.zeros(a.size, dtype=bool)
            return vacio, vacio
        # El máximo se desplaza una vela: incluir la actual haría que el precio
        # nunca pueda superar su propio máximo, y la señal no existiría.
        techo = _anterior(rolling_max(a, self.periodo))
        piso = _anterior(rolling_min(a, self.salida))
        return _cruza_arriba(a, techo), _cruza_abajo(a, piso)


class Tendencia(Strategy):
    """Estar comprado mientras el precio cierre por encima de su media.

    Pensada para velas DIARIAS. A diferencia de las demás, la señal es un ESTADO
    y no un cruce: si el bot arranca con la tendencia ya en marcha, entra, en vez
    de esperar meses al próximo cruce. La salida natural es el cierre por debajo
    de la media; el stop móvil queda sólo para derrumbes y tiene que ser ancho.
    """

    nombre = "tendencia"
    sale_por_senal = True

    def __init__(self, periodo: int = 100):
        periodo = int(periodo)
        if periodo <= 1:
            raise ValueError("El periodo debe ser mayor que 1.")
        self.periodo = periodo

    @property
    def min_candles(self):
        return self.periodo

    def signals(self, closes):
        a = np.asarray(closes, dtype=float)
        media = rolling_mean(a, self.periodo)
        valida = ~np.isnan(media)
        return valida & (a > media), valida & (a < media)


# Registro para que los CLI puedan elegir la estrategia por nombre.
ESTRATEGIAS = {
    "ma_cross": MovingAverageCrossover,
    "reversion": ReversionMedia,
    "rsi": RSIReversion,
    "zscore": ZScoreReversion,
    "breakout": DonchianBreakout,
    "tendencia": Tendencia,
}


def desde_config(cfg):
    """Instancia la estrategia que pide la configuración del bot."""
    nombre = cfg.get("estrategia") or "ma_cross"
    if nombre == "ma_cross":
        return MovingAverageCrossover(cfg["ma_fast"], cfg["ma_slow"])
    if nombre == "tendencia":
        return Tendencia(cfg.get("tendencia_periodo", 100))
    raise ValueError(f"El bot no sabe operar la estrategia {nombre!r}. "
                     f"Usá 'ma_cross' o 'tendencia'.")


def crear(nombre, **params):
    """Instancia una estrategia por nombre, validando los parámetros."""
    if nombre not in ESTRATEGIAS:
        raise ValueError(f"Estrategia desconocida: {nombre!r}. "
                         f"Disponibles: {', '.join(sorted(ESTRATEGIAS))}")
    clase = ESTRATEGIAS[nombre]
    try:
        return clase(**params)
    except TypeError as e:
        import inspect
        acepta = [p for p in inspect.signature(clase).parameters]
        raise ValueError(f"Parámetros inválidos para {nombre!r} ({e}). "
                         f"Acepta: {', '.join(acepta)}") from e


def parse_params(pares):
    """Convierte ['periodo=14', 'umbral=0.03'] en {'periodo': 14, 'umbral': 0.03}.

    Los números se convierten a int o float según corresponda; el resto queda
    como texto."""
    params = {}
    for par in pares or []:
        if "=" not in par:
            raise ValueError(f"Parámetro mal formado: {par!r}. Se espera clave=valor.")
        clave, valor = par.split("=", 1)
        clave, valor = clave.strip(), valor.strip()
        if not clave:
            raise ValueError(f"Parámetro sin nombre: {par!r}.")
        try:
            params[clave] = int(valor)
        except ValueError:
            try:
                params[clave] = float(valor)
            except ValueError:
                params[clave] = valor
    return params
