# Binance Trading Bot

Bot de trading para Binance Spot con estrategia de cruce de medias móviles, GUI,
backtester y gestión de riesgo.

> **Advertencia.** Ningún bot puede garantizar ganancias. Este proyecto incluye un
> backtester justamente para que puedas medir si una estrategia tiene ventaja
> **antes** de arriesgar dinero. Con los parámetros por defecto (MA 10/50, trailing
> 2%, BTCUSDT 1h) el backtest de los últimos 2 años da **pérdida**: profit factor
> 0.65 y −6.6% de capital, con las comisiones explicando más de la mitad del rojo.
> Medí lo tuyo antes de operar. El software es una herramienta, no un consejo
> financiero.

---

## Instalación

Requiere Python 3.10 o superior. Desde la carpeta del proyecto:

```bash
python -m pip install -r requirements.txt
```

Verificá que quedó todo bien antes de seguir:

```bash
python tests/test_bot.py
```

Deberían pasar las 86 pruebas. No tocan la red ni ninguna cuenta.

> Si preferís no instalar nada en tu Python, creá un entorno virtual primero con
> `python -m venv .venv` y activalo (`.venv\Scripts\activate` en Windows). Tené
> en cuenta que después vas a necesitar el entorno activado en cada terminal, y
> la ruta completa a `.venv\Scripts\python.exe` si programás el monitor como
> tarea de Windows.

---

## Seguridad de las claves API

- El `.env` **nunca** se empaqueta en los ejecutables. `build.py` aborta si alguien
  intenta incluirlo, y `.dockerignore` lo excluye de la imagen.
- Si alguna vez distribuiste un `.exe` compilado con una versión anterior,
  **revocá y regenerá tus claves en Binance**: quedaban embebidas en el binario.
- Al crear las claves: sólo *Spot Trading*, **retiros deshabilitados**, y whitelist
  de IP si podés.
- Las claves de testnet y las reales son campos separados. No se pisan entre sí.

---

## Estructura

```
gui.py           Interfaz gráfica
main.py          Lógica del bot (CLI y GUI)
strategy.py      Señales de entrada/salida (6 estrategias, única fuente de verdad)
risk.py          Dimensionado de posición y frenos de riesgo
metrics.py       Métricas de rendimiento (las usan backtest y análisis)
backtest.py      Backtester, optimización y walk-forward
edge.py          ¿La señal de entrada predice algo? (primer filtro)
analisis.py      Análisis del rendimiento real
config.py        Carga, validación y guardado de la configuración
logger.py        Registro de operaciones en CSV
build.py         Compilación de los ejecutables
simulador.py     Simulación: precios reales, órdenes ficticias, sin claves
correr_simulacion.bat  Lanzador de la simulación (Windows)
correr_bot.bat   Lanzador del bot con reinicio automático (Windows)
correr_monitor.bat  Lanzador de la vigilancia (Windows)
testnet_check.py Prueba de integración contra la testnet de Binance
notifier.py      Alertas por Telegram
monitor.py       Vigilancia: latido, riesgo y divergencia vs backtest
tests/test_bot.py  Suite de verificación (105 pruebas, sin red)
```

---

## Paso 0: ¿la señal predice algo?

Un backtest mezcla tres cosas —la señal, la salida y los costos— así que si da
mal no sabés cuál falla. `edge.py` aísla la primera:

```bash
python edge.py --symbol BTCUSDT --interval 1h --days 730
```

Compara el retorno de las velas siguientes a cada señal contra el de una vela
cualquiera. Si no hay diferencia, no hay nada que optimizar: ajustar el stop o
la temporalidad sólo reparte de otra forma una ventaja de cero.

**Usalo como primer filtro de cualquier idea de señal, antes de construirle una
estrategia alrededor.** Tarda segundos; un backtest completo, minutos.

Para medir todas las señales disponibles de una vez:

```bash
python edge.py --comparar --symbol BTCUSDT --interval 1h --days 730
```

Corrige el `t` por **solapamiento de ventanas**: si las señales son más
frecuentes que el horizonte medido, las observaciones no son independientes y el
`t` crudo queda inflado. Sin esa corrección, ruido puede parecer señal.

### Señales disponibles

| nombre | familia | idea |
|---|---|---|
| `ma_cross` | momentum | cruce de medias móviles |
| `breakout` | momentum | supera el máximo de las N velas anteriores |
| `reversion` | reversión | el precio cae X% por debajo de su media |
| `zscore` | reversión | igual, pero medido en desvíos (se adapta a la volatilidad) |
| `rsi` | reversión | el RSI sale de sobreventa |
| `tendencia` | momentum | comprado mientras el cierre esté sobre su media (velas diarias) |

```bash
python edge.py --estrategia rsi --param periodo=14 --param bajo=25
```

### Lo medido hasta ahora

Sobre BTCUSDT y ETHUSDT en 1h, 4h y 1d: **ninguna de las cinco señales muestra
una ventaja que cubra el costo de operar**. `ma_cross` sale negativa en BTC,
`breakout` sale levemente positiva en ETH pero por debajo del 0,30% que cuesta
entrar y salir, y el resto es ruido. Con 25 combinaciones probadas, la cantidad
de resultados "significativos" es la que produciría el azar.

---

## Medí la estrategia completa

```bash
python backtest.py --symbol BTCUSDT --interval 1h --days 730
```

Optimizar sobre todo el histórico (útil para acotar el rango, **no** para decidir:
está sobreajustado por definición):

```bash
python backtest.py --days 730 --optimizar
```

La prueba que realmente importa — ajusta en un tramo y mide en el siguiente, que
nunca se usó para elegir los parámetros:

```bash
python backtest.py --days 730 --walk-forward
```

El backtester descarga las velas del endpoint público de Binance (no necesita
claves) y las cachea en `data/`.

**Qué mirar, en este orden:** profit factor (>1 o no hay nada que hacer), drawdown
máximo (¿podrías aguantarlo sin apagar el bot?), racha perdedora máxima, y cuánto
del resultado se lo comen las comisiones.

Reglas que sigue el backtester para no mentirse a sí mismo: sólo velas cerradas,
la entrada se ejecuta al cierre de la vela que dio la señal, el stop se evalúa
desde la vela siguiente, si stop y objetivo pudieron tocarse en la misma vela se
asume que pegó el stop, y los huecos a la baja salen al precio de apertura.

---

## Simular con precios reales

```bash
python simulador.py              # BTC y ETH, 1000 USDT ficticios cada uno
python simulador.py --informe    # cómo viene, contra comprar y mantener
```

Corre el mismo bot de `main.py` con la estrategia `tendencia` (media de 100 días,
velas diarias, 95% del capital, stop de emergencia del 50%). Los precios son los del mercado
real y las órdenes son ficticias: no usa claves ni toca `config.json`. Descuenta
0,1% de comisión y 0,05% de deslizamiento por lado. Los frenos de riesgo van
apagados, para medir la estrategia y no los frenos.

Todo queda en `simulacion/`; para empezar de cero, borrá esa carpeta. Si la PC
se apaga, al volver revisa qué hicieron los precios mientras tanto y ejecuta el
stop si correspondía. Las señales de entrada y salida, en cambio, se atrasan
hasta que el bot vuelve a correr.

Para vigilarlo: `python monitor.py --simulado BTCUSDT`. Su línea base se genera con:

```bash
python backtest.py --symbol BTCUSDT --interval 1d --days 3400 --estrategia tendencia --param periodo=100 --trailing-stop 0.5 --risk 0.95 --guardar-baseline data/baseline_sim_BTCUSDT.json
```

**Qué esperar.** La estrategia cierra unas 6 o 7 operaciones por año y par, y
pierde en la mayoría: gana por unas pocas tendencias largas. Unos meses de
simulación validan la ejecución; no alcanzan para probar que gana.

Walk-forward 2017-2026, 4 ventanas, fuera de muestra: BTC 26 operaciones, 5
ganadoras, profit factor 1,85, drawdown 34%. ETH 25 operaciones, 7 ganadoras,
1,49 y 50%. Una de las cuatro ventanas perdió en los dos pares. En LTC, XRP y
EOS la misma idea no funcionó.

---

## Probar en testnet (sin dinero real)

La testnet valida la **mecánica** de las órdenes, no la rentabilidad: sus precios
tienen picos falsos que disparan stops que en el mercado real no se tocarían.

Binance tiene una red de prueba con fondos ficticios. **Es idéntica a la real**
para BTCUSDT: mismos filtros, mismo mínimo de 5 USDT y los mismos tipos de orden
(verificado). Así que lo que funciona ahí funciona en producción.

### 1. Conseguir las claves

Entrá a [testnet.binance.vision](https://testnet.binance.vision), iniciá sesión
con GitHub y generá una *HMAC_SHA256 key*. Te da una API key y un secret que
**no** sirven en Binance real, y viceversa. La cuenta viene con saldo ficticio;
si se te acaba, el mismo sitio te deja pedir más.

### 2. Cargarlas

En la pestaña **Configuración**, campos *API Key (Testnet)* y *API Secret
(Testnet)*, con el switch **Testnet** activado. O por variables de entorno:
`TESTNET_API_KEY` y `TESTNET_SECRET_KEY`.

### 3. Probar el ciclo de órdenes

```bash
python testnet_check.py
```

Ejecuta el ciclo completo con ~15 USDT ficticios usando **el mismo código que
el bot en producción**: compra, verifica que la cantidad guardada coincide con
la que Binance acreditó de verdad (el bug de comisiones), coloca el stop, lo
sube, lo cancela y vende. Es la única prueba que valida el código de órdenes:
los tests unitarios corren contra un cliente simulado, o sea contra suposiciones
sobre cómo responde Binance.

Tiene una guarda dura: **aborta si `testnet` no está activo** y si el cliente no
apunta a la red de prueba. Si algo se corta a mitad:

```bash
python testnet_check.py --limpiar
```

Falta una cosa que la prueba normal no cubre: ahí el stop se coloca y se
**cancela**, nunca se lo deja saltar solo. Para ejercitar eso:

```bash
python testnet_check.py --probar-disparo
```

Pone el stop pegado al precio (0,05% por defecto) y espera a que el mercado lo
cruce, para verificar que el bot detecta la ejecución, contabiliza la venta y
cierra la posición. Es el camino que actúa cuando el precio se va en contra y
nadie está mirando. Si el precio no baja en el plazo, no es un fallo: reintentá
con `--disparo-pct` más chico o `--disparo-min` más largo.

### 4. Dejarlo corriendo semanas

**Antes de arrancar, generá la línea base** con los mismos parámetros que va a
usar el bot, o el monitor no tendrá contra qué comparar:

```bash
python backtest.py --days 730 --walk-forward --guardar-baseline
```

Después, dos ventanas:

```bash
correr_bot.bat        REM el bot; se reinicia solo si se cae
correr_monitor.bat    REM la vigilancia, revisa cada 10 minutos
```

`correr_bot.bat` valida la configuración antes de arrancar y no sigue si algo
está mal. Si el bot muere, espera 60 segundos y vuelve a levantarlo: al arrancar
reconcilia el estado contra la cuenta, así que reiniciar es seguro.

**Tres cosas que hacen la diferencia en una corrida larga:**

1. **Desactivá la suspensión.** Una PC dormida es un bot muerto:
   ```bash
   powercfg /change standby-timeout-ac 0
   ```
2. **Configurá Telegram.** Sin alertas te enterás de que se rompió dentro de dos
   semanas. Con alertas, en el momento.
3. **Dejá el monitor corriendo.** Es lo que avisa si el bot dejó de dar señales
   de vida o si quedó una posición sin stop.

Los resultados van a `trades_testnet.csv`, **separado de `trades.csv`**: mezclar
un PnL de juguete con el real haría mentir al análisis y a la comparación contra
el backtest. El bot elige el archivo solo según el modo.

#### Cuánto tarda en haber datos útiles

Con `1h` y MA 10/50 la frecuencia histórica es de **0,13 operaciones por día**:

| tiempo corriendo | operaciones esperadas |
|---|---|
| 1 semana | ~1 |
| 1 mes | ~4 |
| 3 meses | ~12 |
| 5 meses | ~20 (mínimo para comparar contra el backtest) |

O sea: **unas semanas alcanzan para validar que el bot funciona sin romperse, no
para saber si la estrategia sirve.** Para lo segundo hacen falta meses, y el
backtest ya anticipó que no sirve.

Si querés datos estadísticos más rápido, usá una temporalidad menor — pero
regenerá la línea base para ella, porque son parámetros distintos:

```bash
python backtest.py --interval 15m --days 365 --walk-forward --guardar-baseline
```

---

## Uso

### Interfaz gráfica

```bash
python gui.py
```

Configurá las claves, la estrategia y el riesgo en la pestaña **Configuración**,
y arrancá desde la pestaña **Bot**. Con la testnet desactivada la app pide
confirmación explícita antes de operar con dinero real.

### Consola

```bash
python main.py
```

Usa el `config.json` del directorio. Las credenciales pueden venir del entorno
(`BINANCE_API_KEY`, `BINANCE_SECRET_KEY`, `TESTNET_API_KEY`, `TESTNET_SECRET_KEY`),
que pisan lo que haya en el archivo y no se guardan en disco.

---

## Configuración

### Estrategia
| Clave | Qué hace |
|---|---|
| `symbol`, `interval` | Par y temporalidad |
| `estrategia` | `ma_cross` (por defecto) o `tendencia` |
| `tendencia_periodo` | Velas de la media de `tendencia`. Usala con `interval` = `1d` y stop ancho |
| `ma_fast`, `ma_slow` | Periodos de las medias. La rápida debe ser menor |
| `exit_on_cross` | Cerrar también en el cruce bajista |
| `take_profit` | Objetivo fijo. `0` = sólo sale por stop |

### Tamaño de la posición
| Clave | Qué hace |
|---|---|
| `usdt_amount` | Capital asignado al bot |
| `sizing_mode` | `fixed_fraction` o `risk_based` |
| `risk` | Según el modo (ver abajo) |
| `max_position_pct` | Tope duro del tamaño |

**`fixed_fraction`** (por defecto): la posición es `capital × risk`. Es el
comportamiento histórico del bot — `risk` es en realidad el *tamaño*, no el riesgo.

**`risk_based`**: se arriesga `capital × risk` y el tamaño sale de la distancia al
stop, así toda operación perdedora cuesta lo mismo. **Ojo: agranda mucho la
posición.** Con capital 1000, `risk` 1% y stop 2%, `fixed_fraction` compra 10 USDT
y `risk_based` compra 500 (topado por `max_position_pct`). El default queda en
`fixed_fraction` a propósito, para que nadie multiplique su exposición sin querer.

### Protección
| Clave | Qué hace |
|---|---|
| `trailing_stop` | Caída desde el máximo que dispara la venta |
| `stop_on_exchange` | Deja el stop puesto **en Binance** |
| `stop_limit_offset` | Cuánto por debajo del disparo va el límite |

Con `stop_on_exchange` activado la posición queda protegida aunque cierres la app,
se corte internet o se apague la PC. El bot sube el stop cuando el precio hace
máximos nuevos, y detecta cuándo se ejecutó. Es la diferencia entre tener un stop
y creer que lo tenés.

### Frenos de riesgo (`0` = desactivado)
| Clave | Qué hace |
|---|---|
| `max_daily_loss_pct` | Deja de abrir posiciones el resto del día |
| `max_daily_trades` | Tope de operaciones diarias |
| `max_consecutive_losses` | Frena tras N pérdidas seguidas |
| `max_drawdown_pct` | Frena si el capital cae ese % desde su máximo |

El freno diario se levanta solo al día siguiente. Los de racha y drawdown son
permanentes hasta que los levantes a mano (botón **Reanudar tras freno**): si
saltaron, algo hay que revisar antes de seguir.

---

## Monitoreo

Dos piezas: el bot **avisa** por Telegram cuando pasa algo, y `monitor.py` **vigila**
desde afuera que el bot siga vivo y que el rendimiento real se parezca al previsto.

### Alertas desde el bot

Configurá `notify_telegram_token` y `notify_telegram_chat_id` (el token lo da
[@BotFather](https://t.me/BotFather), el chat id [@userinfobot](https://t.me/userinfobot))
y usá **Probar envío** en la pestaña Configuración. El bot avisa al arrancar y al
detenerse, en cada compra y venta con el PnL real, cuando un freno de riesgo salta,
y cuando una posición queda sin stop en el exchange.

Las alertas se deduplican por tipo: "posición sin stop" no te llega una vez por
minuto. Y un fallo de red al enviar **nunca** tumba al bot.

### El monitor

```bash
python monitor.py                 # un chequeo y sale
python monitor.py --watch         # revisa cada 5 minutos
python monitor.py --json          # informe en JSON
```

No usa credenciales de Binance. Lee sólo `state.json`, `trades.csv` y la línea
base — un proceso que vigila no tiene por qué poder tocar la cuenta.

Chequea: si el bot dejó de dar señales de vida (escribe un latido en cada ciclo),
si está frenado por riesgo, si hay una posición sin stop, el drawdown y la pérdida
del día. Sale con código `1` si hay alertas críticas, así que sirve en el
Programador de tareas de Windows o en un cron.

### Divergencia contra el backtest

El chequeo más útil. Primero generá la línea base:

```bash
python backtest.py --days 730 --walk-forward --guardar-baseline
```

Después, el monitor compara lo que hace el bot en vivo contra lo que el backtest
predijo, con una prueba estadística: marca aviso a partir de 2 desvíos y alerta a
partir de 3, y **no compara hasta tener 20 operaciones cerradas** — con menos,
cualquier diferencia es ruido.

Si la tasa de aciertos o el resultado medio por operación se apartan, algo pasa:
fills peores que los modelados, slippage real mayor, un bug, o el mercado cambió
de régimen. Ejemplo de salida real:

```
[!] El bot no da señales hace 120 minutos.
[!] Hay una posición abierta SIN stop puesto en Binance.
[!] La tasa de aciertos se aparta del backtest (-4.0 desvíos).
      En vivo: 0.0%  |  backtest: 39.3%  (n=25)
```

---

## Tests

```bash
python tests/test_bot.py
```

86 pruebas con un cliente de Binance simulado: no tocan la red ni ninguna cuenta.
Cubren las señales, las comisiones, el stop en el exchange, la reconciliación del
estado, los frenos de riesgo, las alertas, el monitor y las garantías
anti-look-ahead del backtester.

---

## Compilación

```bash
pip install -r requirements.txt --upgrade
pip install pyinstaller
python build.py
```

Genera `BinanceBot_GUI_vX.X.X.exe` y `BinanceBot_CLI_vX.X.X.exe` en `dist/` e
incrementa `version.txt`.

---

## Camino recomendado antes de poner dinero real

1. Correr `--walk-forward` y mirar el resultado **fuera de muestra**.
2. Si no da ventaja, no seguir: cambiar la estrategia o los parámetros, y volver a 1.
3. Si da ventaja, probar las órdenes en **testnet**, dejarlo en **simulación** y comparar contra lo que predijo
   el backtest. Si no coinciden, el backtest miente.
4. Recién ahí, dinero real y en cantidad que puedas perder.

---

## Licencia

MIT. Ver `LICENSE.md`.
