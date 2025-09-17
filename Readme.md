# Binance Trading Bot

Este es un bot de trading para Binance que opera con una estrategia de cruce de medias móviles. Ha sido diseñado para ser fácil de usar, configurar y extender.

---

## ✨ Características Principales

- **Doble Interfaz**: Ejecuta el bot con una **interfaz gráfica (GUI)** amigable o en modo **consola (CLI)** para servidores.
- **Estrategia Personalizable**: Implementa una estrategia de cruce de medias móviles (rápida y lenta) que puedes ajustar.
- **Gestión de Riesgo**: Controla el capital a arriesgar en cada operación.
- **Trailing Stop**: Protege tus ganancias con un stop loss dinámico que sigue el precio.
- **Soporte para Testnet**: Prueba tus estrategias sin arriesgar dinero real en el entorno de pruebas de Binance.
- **Compilación Sencilla**: Genera los ejecutables para Windows con un solo comando.
- **Versioning Automático**: Cada compilación genera una nueva versión para un mejor seguimiento.
- **Análisis de Trades**: Visualiza el rendimiento de tus operaciones con gráficos y un resumen detallado.

---

## 📁 Estructura del Proyecto

```
/
├── gui.py              # Interfaz gráfica de usuario (GUI)
├── main.py             # Lógica principal del bot (para CLI y GUI)
├── build.py            # Script para compilar los ejecutables
├── config.py           # Carga y guarda la configuración
├── strategy.py         # Implementación de la estrategia de trading
├── logger.py           # Registro de trades en un archivo CSV
├── analisis.py         # Lógica para analizar y graficar el rendimiento
├── requirements.txt    # Dependencias de Python
├── version.txt         # Archivo de versionado automático
├── logo.ico            # Icono de la aplicación
└── Readme.md           # Este archivo
```

> **Nota**: Archivos como `trades.csv` y `state.json` se generan automáticamente en la raíz del proyecto.

---

## 🚀 Uso

Este proyecto se puede ejecutar de dos maneras: a través de la interfaz gráfica o como una aplicación de consola.

### 1. Interfaz Gráfica (GUI)

Es la forma más sencilla de usar el bot. No necesitas interactuar con la línea de comandos.

1.  Ve a la sección de [**Releases**](https://github.com/tu_usuario/tu_repo/releases) de este repositorio.
2.  Descarga el archivo `BinanceBot_GUI_vX.X.X.exe` más reciente.
3.  Ejecuta el archivo.

La aplicación te permitirá:
- **Configurar** tus claves de API, la estrategia y la gestión de riesgo.
- **Iniciar y detener** el bot con un solo clic.
- **Ver logs** en tiempo real.
- **Analizar** el rendimiento histórico de tus trades.

![Interfaz Gráfica](https://i.imgur.com/link_a_tu_imagen.png) <!-- Reemplaza con una captura de tu GUI -->

### 2. Consola (CLI)

Ideal para ejecutar el bot en un servidor o VPS.

1.  Descarga el ejecutable `BinanceBot_CLI_vX.X.X.exe` desde la sección de [**Releases**](https://github.com/tu_usuario/tu_repo/releases).
2.  Abre una terminal o PowerShell y ejecuta el bot.

```bash
./BinanceBot_CLI_vX.X.X.exe
```

El bot comenzará a operar usando la configuración definida en el archivo `config.py`. Asegúrate de haber configurado tus credenciales antes de ejecutarlo.

---

## 🛠️ Compilación (Para Desarrolladores)

Si has modificado el código y quieres generar tus propios ejecutables, sigue estos pasos:

1.  **Clona el repositorio**:
    ```bash
    git clone https://github.com/tu_usuario/tu_repo.git
    cd tu_repo
    ```

2.  **Instala las dependencias**:
    ```bash
    pip install -r requirements.txt --upgrade
    pip install pyinstaller
    ```

3.  **Ejecuta el script de compilación**:
    ```bash
    python build.py
    ```

Este comando hará lo siguiente:
- Leerá el número de versión actual desde `version.txt`.
- Generará dos ejecutables en la carpeta `dist/`:
  - `BinanceBot_GUI_vX.X.X.exe` (versión con interfaz gráfica).
  - `BinanceBot_CLI_vX.X.X.exe` (versión de consola).
- Incrementará el número de versión en `version.txt` para la próxima compilación.

---

## ⚙️ Configuración

La configuración se gestiona principalmente desde la pestaña **"Configuración"** en la interfaz gráfica. Sin embargo, también puedes modificar el archivo `config.py` directamente.

#### Variables de Entorno (Opcional)

Para mayor seguridad, puedes usar un archivo `.env` para tus claves de API. El bot las cargará si el archivo existe.

Crea un archivo `.env` en la raíz del proyecto:
```dotenv
# Claves para trading real (Spot)
API_KEY=tu_api_key_real
API_SECRET=tu_secret_key_real

# Activar modo de prueba (1 = activado, 0 = desactivado)
TESTNET=1
```
> **Importante**: Añade `.env` a tu `.gitignore` para no subir tus claves a un repositorio.

---

## 🤝 Contribuciones

Las contribuciones son bienvenidas. Si quieres mejorar el bot, sigue estos pasos:

1.  Haz un *fork* de este repositorio.
2.  Crea una nueva rama (`git checkout -b feature/mi-mejora`).
3.  Haz tus cambios y envía un *pull request*.

---

## ⚖️ Licencia

Este proyecto está bajo la licencia MIT. Consulta `LICENSE.md` para más detalles.
