import tkinter
import customtkinter as ctk
from tkinter import messagebox
import queue
from PIL import Image
import sys
import os

# Importaciones de nuestro proyecto
import config
from analisis import analizar_trades_para_gui
from main import Bot

# Importaciones para el gráfico de Matplotlib
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg


# --- CLASE PARA TOOLTIPS ---
class Tooltip:
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tooltip_window = None
        self.widget.bind("<Enter>", self.show_tooltip)
        self.widget.bind("<Leave>", self.hide_tooltip)

    def show_tooltip(self, event):
        if self.tooltip_window or not self.text:
            return
        x, y, _, _ = self.widget.bbox("insert")
        x = x + self.widget.winfo_rootx() + 25
        y = y + self.widget.winfo_rooty() + 25
        self.tooltip_window = tw = ctk.CTkToplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        label = ctk.CTkLabel(tw, text=self.text, corner_radius=5,
                             fg_color="#333333", text_color="#FFFFFF",
                             wraplength=380, justify="left")
        label.pack(ipadx=5, ipady=3)

    def hide_tooltip(self, event):
        if self.tooltip_window:
            self.tooltip_window.destroy()
        self.tooltip_window = None


# --- FUNCIÓN PARA RUTAS DE RECURSOS ---
def resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, relative_path)


# --- Configuración de la Apariencia ---
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")
BINANCE_YELLOW = "#F0B90B"

# Campos guardados como fracción (0.02) pero mostrados como porcentaje (2).
PERCENT_FIELDS = {"risk", "trailing_stop", "take_profit", "max_position_pct",
                  "stop_limit_offset", "max_daily_loss_pct", "max_drawdown_pct"}
INT_FIELDS = {"ma_fast", "ma_slow", "max_daily_trades",
              "max_consecutive_losses", "poll_seconds"}
FLOAT_FIELDS = {"usdt_amount"}

TOOLTIP_TEXTS = {
    "api_key": "Clave API de Binance para operar en REAL. Restringila a Spot y sin retiros.",
    "api_secret": "Clave secreta de la API real. Trátala como una contraseña.",
    "testnet_api_key": "Clave API de la testnet (testnet.binance.vision). Es distinta de la real.",
    "testnet_api_secret": "Clave secreta de la testnet.",
    "symbol": "El par de mercado a operar. Ejemplo: BTCUSDT, ETHUSDT.",
    "interval": "La temporalidad de las velas para la estrategia. '1h' = 1 hora.",
    "ma_fast": "Periodo de la media móvil rápida. Debe ser menor que la lenta.",
    "ma_slow": "Periodo de la media móvil lenta.",
    "exit_on_cross": "Además del stop, cerrar cuando la media rápida cruza hacia abajo.",
    "take_profit": "Objetivo fijo de ganancia. 0 = desactivado, sólo sale por stop.",
    "usdt_amount": "Capital en USDT asignado al bot. Sirve de referencia para el tamaño y los topes.",
    "risk": "En modo 'fixed_fraction' es el tamaño de la posición sobre el capital. "
            "En 'risk_based' es cuánto estás dispuesto a perder por operación.",
    "sizing_mode": "fixed_fraction: posición = capital x riesgo (comportamiento clásico). "
                   "risk_based: el tamaño sale de la distancia al stop, así una operación "
                   "pierde siempre lo mismo. OJO: agranda mucho la posición.",
    "max_position_pct": "Tope duro del tamaño de la posición sobre el capital. "
                        "Sólo aplica en modo risk_based.",
    "trailing_stop": "Caída desde el precio máximo que dispara la venta. Ejemplo: 2 para 2%.",
    "stop_on_exchange": "Deja el stop puesto en Binance. Así protege aunque cierres la app "
                        "o se corte internet. Recomendado.",
    "stop_limit_offset": "Cuánto por debajo del disparo se pone el límite del stop, para que "
                         "llegue a ejecutarse en una caída rápida.",
    "max_daily_loss_pct": "Si la pérdida del día llega a este % del capital, el bot deja de "
                          "abrir posiciones hasta el día siguiente. 0 = desactivado.",
    "max_daily_trades": "Máximo de operaciones por día. 0 = sin límite.",
    "max_consecutive_losses": "Frena el bot tras N pérdidas seguidas. 0 = desactivado.",
    "max_drawdown_pct": "Frena el bot si el capital cae este % desde su máximo. 0 = desactivado.",
    "testnet": "Modo de prueba. Con esto apagado se opera con DINERO REAL.",
    "poll_seconds": "Cada cuántos segundos revisa el mercado.",
    "notify_enabled": "Enviar avisos a Telegram: compras, ventas, frenos de riesgo "
                      "y posiciones sin stop.",
    "notify_telegram_token": "Token del bot de Telegram. Se obtiene hablándole a @BotFather.",
    "notify_telegram_chat_id": "Tu chat_id de Telegram. Se obtiene hablándole a @userinfobot.",
}


class App(ctk.CTk):
    def __init__(self):
        super().__init__()

        # --- Cargar Versión ---
        try:
            with open(resource_path("version.txt"), 'r') as f:
                self.version = f.read().strip()
        except FileNotFoundError:
            self.version = "?.?.?"

        self.title(f"Binance Trading Bot v{self.version}")
        self.geometry("900x780")
        try:
            self.iconbitmap(resource_path('logo.ico'))
        except Exception:
            pass
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.tab_view = ctk.CTkTabview(self, fg_color="#2B2B2B")
        self.tab_view.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")
        self.tab_view.add("Bot")
        self.tab_view.add("Análisis")
        self.tab_view.add("Configuración")
        self.crear_widgets_bot(self.tab_view.tab("Bot"))
        self.crear_widgets_analisis(self.tab_view.tab("Análisis"))
        self.crear_widgets_configuracion(self.tab_view.tab("Configuración"))
        self.log_queue = queue.Queue()
        self.bot = Bot(log_queue=self.log_queue)
        self.load_config_to_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.after(100, self.procesar_cola_logs)

    # ------------------------------------------------------------- pestañas

    def crear_widgets_bot(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(2, weight=1)
        top_frame = ctk.CTkFrame(tab, fg_color="transparent")
        top_frame.grid(row=0, column=0, padx=20, pady=20, sticky="ew")
        top_frame.grid_columnconfigure(1, weight=1)
        try:
            logo_image = ctk.CTkImage(Image.open(resource_path("logo.png")), size=(48, 48))
            logo_label = ctk.CTkLabel(top_frame, image=logo_image, text="")
            logo_label.grid(row=0, column=0, rowspan=2, padx=(0, 20))
        except Exception:
            pass
        self.status_label = ctk.CTkLabel(top_frame, text="Estado: Detenido",
                                         font=ctk.CTkFont(size=18, weight="bold"))
        self.status_label.grid(row=0, column=1, sticky="w")
        self.modo_label = ctk.CTkLabel(top_frame, text="", font=ctk.CTkFont(size=12))
        self.modo_label.grid(row=0, column=2, sticky="e", padx=10)

        control_frame = ctk.CTkFrame(top_frame, fg_color="transparent")
        control_frame.grid(row=1, column=1, sticky="w", pady=(5, 0))
        self.start_button = ctk.CTkButton(control_frame, text="Iniciar Bot",
                                          command=self.iniciar_bot, fg_color=BINANCE_YELLOW,
                                          text_color="#000000", hover_color="#D9A60A")
        self.start_button.pack(side="left", padx=(0, 5))
        self.stop_button = ctk.CTkButton(control_frame, text="Detener Bot",
                                         command=self.detener_bot, state="disabled")
        self.stop_button.pack(side="left", padx=5)
        self.diag_button = ctk.CTkButton(control_frame, text="Diagnóstico",
                                         command=self.ejecutar_diagnostico,
                                         fg_color="#2F5D8A", hover_color="#3A6FA5")
        self.diag_button.pack(side="left", padx=5)
        Tooltip(self.diag_button,
                "Corre los chequeos del monitor: si el bot está vivo, si hay una "
                "posición sin stop, el drawdown, y si el rendimiento real se aparta "
                "del backtest.")
        self.reset_button = ctk.CTkButton(control_frame, text="Reanudar tras freno",
                                          command=self.reanudar_tras_freno,
                                          fg_color="#8B4513", hover_color="#A0522D")
        self.reset_button.pack(side="left", padx=5)
        Tooltip(self.reset_button,
                "Si el bot se frenó por pérdida diaria, racha o drawdown, esto levanta "
                "el freno. Revisá antes qué pasó.")

        log_frame = ctk.CTkFrame(tab, fg_color="#1C1C1C")
        log_frame.grid(row=2, column=0, padx=20, pady=(0, 20), sticky="nsew")
        self.log_area = ctk.CTkTextbox(log_frame, wrap=tkinter.WORD, state='disabled',
                                       fg_color="transparent")
        self.log_area.pack(fill="both", expand=True, padx=10, pady=10)

    def crear_widgets_analisis(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        self.run_analysis_button = ctk.CTkButton(tab, text="Ejecutar Análisis de Trades",
                                                 command=self.ejecutar_analisis,
                                                 fg_color=BINANCE_YELLOW, text_color="#000000",
                                                 hover_color="#D9A60A")
        self.run_analysis_button.grid(row=0, column=0, padx=20, pady=20, sticky="w")
        self.results_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.results_frame.grid(row=1, column=0, padx=20, pady=(0, 20), sticky="nsew")
        self.results_frame.grid_rowconfigure(0, weight=1)
        self.results_frame.grid_columnconfigure(0, weight=1)
        self.canvas_frame = ctk.CTkFrame(self.results_frame, fg_color="#1C1C1C")
        self.canvas_frame.grid(row=0, column=0, sticky="nsew")
        self.summary_text = ctk.CTkTextbox(self.results_frame, wrap="none", height=200,
                                           state='disabled', fg_color="#1C1C1C",
                                           font=ctk.CTkFont(family="Consolas", size=12))
        self.summary_text.grid(row=1, column=0, sticky="ew", pady=(10, 0))

    def crear_widgets_configuracion(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        cont = ctk.CTkScrollableFrame(tab, fg_color="transparent")
        cont.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        cont.grid_columnconfigure(0, weight=1)
        self.config_scroll = cont
        self.config_entries = {}
        fila = 0

        # --- Credenciales ---
        api_frame = self._seccion(cont, fila, "Credenciales de Binance")
        fila += 1
        self.config_entries['api_key'] = self._campo(api_frame, "API Key (REAL)", 1, key='api_key')
        self.config_entries['api_secret'] = self._campo(api_frame, "API Secret (REAL)", 2, show="*", key='api_secret')
        self.config_entries['testnet_api_key'] = self._campo(api_frame, "API Key (Testnet)", 3, key='testnet_api_key')
        self.config_entries['testnet_api_secret'] = self._campo(api_frame, "API Secret (Testnet)",
                                                                4, show="*",
                                                                key='testnet_api_secret')
        self.config_entries['testnet'] = self._switch(api_frame, "Testnet (dinero de prueba)", 5,
                                                      key='testnet',
                                                      command=self._aviso_modo_real)
        self.aviso_modo = ctk.CTkLabel(api_frame, text="", text_color="#FF5252",
                                       font=ctk.CTkFont(size=12, weight="bold"))
        self.aviso_modo.grid(row=6, column=0, columnspan=4, sticky="w", pady=(5, 0))

        # --- Mercado y estrategia ---
        mk = self._seccion(cont, fila, "Mercado y Estrategia")
        fila += 1
        self.config_entries['symbol'] = self._campo(mk, "Símbolo", 1, col=0, key='symbol')
        self.config_entries['interval'] = self._campo(
            mk, "Intervalo", 1, col=2,
            options=["1m", "5m", "15m", "30m", "1h", "4h", "1d"], key='interval')
        self.config_entries['ma_fast'] = self._campo(mk, "MA Rápida", 2, col=0, key='ma_fast')
        self.config_entries['ma_slow'] = self._campo(mk, "MA Lenta", 2, col=2, key='ma_slow')
        self.config_entries['take_profit'] = self._campo(mk, "Take Profit (%)", 3, col=0, key='take_profit')
        self.config_entries['exit_on_cross'] = self._switch(mk, "Salir en cruce bajista", 3,
                                                            col=2, key='exit_on_cross')

        # --- Tamaño de la posición ---
        sz = self._seccion(cont, fila, "Tamaño de la Posición")
        fila += 1
        self.config_entries['usdt_amount'] = self._campo(sz, "Capital (USDT)", 1, col=0, key='usdt_amount')
        self.config_entries['sizing_mode'] = self._campo(
            sz, "Modo de dimensionado", 1, col=2,
            options=["fixed_fraction", "risk_based"], key='sizing_mode')
        self.config_entries['risk'] = self._campo(sz, "Riesgo por Trade (%)", 2, col=0, key='risk')
        self.config_entries['max_position_pct'] = self._campo(sz, "Posición máxima (%)", 2, col=2, key='max_position_pct')

        # --- Protección ---
        pr = self._seccion(cont, fila, "Protección de la Posición")
        fila += 1
        self.config_entries['trailing_stop'] = self._campo(pr, "Trailing Stop (%)", 1, col=0, key='trailing_stop')
        self.config_entries['stop_limit_offset'] = self._campo(pr, "Margen del límite (%)", 1, col=2, key='stop_limit_offset')
        self.config_entries['stop_on_exchange'] = self._switch(
            pr, "Dejar el stop puesto en Binance", 2, key='stop_on_exchange')

        # --- Frenos de riesgo ---
        rk = self._seccion(cont, fila, "Frenos de Riesgo  (0 = desactivado)")
        fila += 1
        self.config_entries['max_daily_loss_pct'] = self._campo(rk, "Pérdida diaria máx (%)", 1, col=0, key='max_daily_loss_pct')
        self.config_entries['max_drawdown_pct'] = self._campo(rk, "Drawdown máx (%)", 1, col=2, key='max_drawdown_pct')
        self.config_entries['max_daily_trades'] = self._campo(rk, "Operaciones por día", 2, col=0, key='max_daily_trades')
        self.config_entries['max_consecutive_losses'] = self._campo(rk, "Pérdidas seguidas", 2, col=2, key='max_consecutive_losses')
        self.config_entries['poll_seconds'] = self._campo(rk, "Revisar cada (seg)", 3, col=0, key='poll_seconds')

        # --- Alertas ---
        al = self._seccion(cont, fila, "Alertas por Telegram")
        fila += 1
        self.config_entries['notify_telegram_token'] = self._campo(
            al, "Token del bot", 1, col=0, show="*", key='notify_telegram_token')
        self.config_entries['notify_telegram_chat_id'] = self._campo(
            al, "Chat ID", 1, col=2, key='notify_telegram_chat_id')
        self.config_entries['notify_enabled'] = self._switch(
            al, "Enviar alertas", 2, key='notify_enabled')
        self.test_telegram_button = ctk.CTkButton(al, text="Probar envío",
                                                  command=self.probar_telegram,
                                                  width=120)
        self.test_telegram_button.grid(row=2, column=2, sticky="w", pady=4)
        self.telegram_status = ctk.CTkLabel(al, text="", wraplength=760, justify="left")
        self.telegram_status.grid(row=3, column=0, columnspan=4, sticky="w",
                                  padx=10, pady=(0, 10))

        # --- Guardar ---
        acciones = ctk.CTkFrame(cont, fg_color="transparent")
        acciones.grid(row=fila, column=0, sticky="ew", padx=10, pady=20)
        self.save_button = ctk.CTkButton(acciones, text="Guardar Configuración",
                                         command=self.save_config_from_ui,
                                         fg_color=BINANCE_YELLOW, text_color="#000000",
                                         hover_color="#D9A60A")
        self.save_button.pack(side="left")
        self.save_status_label = ctk.CTkLabel(acciones, text="", wraplength=520,
                                              justify="left")
        self.save_status_label.pack(side="left", padx=20)

    # ------------------------------------------------------------- helpers UI

    def _seccion(self, master, fila, titulo):
        marco = ctk.CTkFrame(master)
        marco.grid(row=fila, column=0, sticky="ew", padx=10, pady=(10, 0))
        for c in (1, 3):
            marco.grid_columnconfigure(c, weight=1)
        ctk.CTkLabel(marco, text=titulo, font=ctk.CTkFont(size=14, weight="bold")
                     ).grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(10, 8))
        return marco

    def _campo(self, master, label, row, col=0, show=None, options=None, key=None):
        etiqueta = ctk.CTkLabel(master, text=label)
        etiqueta.grid(row=row, column=col, sticky="w", padx=(10, 10), pady=4)
        tip = TOOLTIP_TEXTS.get(key)
        if tip:
            Tooltip(etiqueta, tip)
        if options:
            entry = ctk.CTkOptionMenu(master, values=options)
        else:
            entry = ctk.CTkEntry(master, show=show)
        entry.grid(row=row, column=col + 1, sticky="ew", padx=(0, 15), pady=4)
        return entry

    def _switch(self, master, label, row, col=0, key=None, command=None):
        etiqueta = ctk.CTkLabel(master, text=label)
        etiqueta.grid(row=row, column=col, sticky="w", padx=(10, 10), pady=4)
        tip = TOOLTIP_TEXTS.get(key)
        if tip:
            Tooltip(etiqueta, tip)
        sw = ctk.CTkSwitch(master, text="", command=command)
        sw.grid(row=row, column=col + 1, sticky="w", pady=4)
        return sw

    def _aviso_modo_real(self):
        """Avisa fuerte al pasar de testnet a dinero real."""
        en_testnet = bool(self.config_entries['testnet'].get())
        if en_testnet:
            self.aviso_modo.configure(text="")
            self.modo_label.configure(text="")
            return
        confirmar = messagebox.askyesno(
            "Pasar a dinero real",
            "Vas a desactivar la testnet.\n\n"
            "A partir de que guardes y arranques el bot, las órdenes se ejecutan con "
            "DINERO REAL de tu cuenta de Binance.\n\n"
            "¿Seguro?",
            icon='warning')
        if not confirmar:
            self.config_entries['testnet'].select()
            self.aviso_modo.configure(text="")
            return
        self.aviso_modo.configure(text="MODO REAL ACTIVO: las órdenes usan dinero de verdad.")

    # ------------------------------------------------------------- config I/O

    def load_config_to_ui(self):
        cfg = config.load_config(aplicar_entorno=False)
        for key, widget in self.config_entries.items():
            valor = cfg.get(key)
            if key in PERCENT_FIELDS:
                valor = round(float(valor or 0) * 100, 6)
            if isinstance(widget, ctk.CTkEntry):
                widget.delete(0, tkinter.END)
                widget.insert(0, "" if valor is None else str(valor))
            elif isinstance(widget, ctk.CTkOptionMenu):
                widget.set(str(valor))
            elif isinstance(widget, ctk.CTkSwitch):
                widget.select() if valor else widget.deselect()
        self.modo_label.configure(
            text="" if cfg.get("testnet") else "MODO REAL",
            text_color="#FF5252")
        self.aviso_modo.configure(
            text="" if cfg.get("testnet") else "MODO REAL ACTIVO: las órdenes usan dinero de verdad.")

    def save_config_from_ui(self):
        try:
            actual = config.load_config(aplicar_entorno=False)
            nueva = dict(actual)
            for key, widget in self.config_entries.items():
                if isinstance(widget, ctk.CTkSwitch):
                    nueva[key] = bool(widget.get())
                else:
                    nueva[key] = widget.get()

            for key in PERCENT_FIELDS:
                nueva[key] = float(str(nueva[key]).replace("%", "").strip() or 0) / 100.0
            for key in INT_FIELDS:
                nueva[key] = int(float(str(nueva[key]).strip() or 0))
            for key in FLOAT_FIELDS:
                nueva[key] = float(str(nueva[key]).strip() or 0)
            nueva['symbol'] = str(nueva['symbol']).strip().upper()

            problemas = config.validate_config(nueva)
            # Las credenciales pueden venir del entorno; no bloquear por eso.
            problemas = [p for p in problemas if "credenciales" not in p.lower()]
            if problemas:
                self.save_status_label.configure(
                    text="No se guardó:\n- " + "\n- ".join(problemas), text_color="#FF5252")
                return

            ok, msg = config.save_config(nueva)
            if ok:
                self.save_status_label.configure(text="¡Guardado!", text_color="#00A765")
                self.modo_label.configure(text="" if nueva.get("testnet") else "MODO REAL",
                                          text_color="#FF5252")
            else:
                self.save_status_label.configure(text=f"Error: {msg}", text_color="#FF5252")
        except (ValueError, TypeError):
            self.save_status_label.configure(text="Error: revisá los valores numéricos.",
                                             text_color="#FF5252")
        except Exception as e:
            self.save_status_label.configure(text=f"Error inesperado: {e}", text_color="#FF5252")
        self.after(6000, lambda: self.save_status_label.configure(text=""))

    def set_config_state(self, state):
        for widget in self.config_entries.values():
            widget.configure(state=state)
        self.save_button.configure(state=state)

    # ---------------------------------------------------------------- acciones

    def iniciar_bot(self):
        cfg = config.load_config()
        problemas = config.validate_config(cfg)
        if problemas:
            messagebox.showerror("Configuración inválida",
                                 "No se puede arrancar:\n\n- " + "\n- ".join(problemas))
            return
        if not cfg.get("testnet"):
            if not messagebox.askyesno(
                    "Confirmar operación real",
                    f"El bot va a operar {cfg['symbol']} con DINERO REAL.\n\n"
                    f"Capital asignado: {cfg['usdt_amount']:.2f} USDT\n"
                    f"Modo de dimensionado: {cfg['sizing_mode']}\n\n"
                    "¿Confirmás?", icon='warning'):
                return
        self.set_config_state("disabled")
        self.start_button.configure(state="disabled")
        self.run_analysis_button.configure(state="disabled")
        self.bot.start()
        self.stop_button.configure(state="normal")
        self.status_label.configure(text="Estado: Corriendo")

    def detener_bot(self):
        self.log_message("Enviando señal de detención...")
        self.bot.stop()
        self.stop_button.configure(state="disabled")

    def ejecutar_diagnostico(self):
        """Corre los chequeos de monitor.py y los vuelca en el log."""
        import monitor
        self.diag_button.configure(state="disabled")
        try:
            cfg = config.load_config(aplicar_entorno=False)
            hallazgos, informe = monitor.revisar(cfg)
            self.log_message("\n" + monitor.formatear(hallazgos, informe))
            criticos = [h for h in hallazgos if h.nivel == "alert"]
            if criticos:
                self.log_message(f"--> {len(criticos)} alerta/s crítica/s. Revisalas antes "
                                 f"de seguir operando.")
            else:
                self.log_message("--> Sin alertas críticas.")
        except Exception as e:
            self.log_message(f"No se pudo correr el diagnóstico: {e}")
        finally:
            self.diag_button.configure(state="normal")

    def probar_telegram(self):
        """Manda un mensaje de prueba con lo que hay escrito en los campos,
        sin necesidad de guardar primero."""
        from notifier import Notifier
        cfg = {
            "notify_enabled": True,
            "notify_telegram_token": self.config_entries['notify_telegram_token'].get(),
            "notify_telegram_chat_id": self.config_entries['notify_telegram_chat_id'].get(),
        }
        self.telegram_status.configure(text="Enviando...", text_color="#AAAAAA")
        self.update_idletasks()
        ok, detalle = Notifier(cfg, log=self.log_message).probar()
        self.telegram_status.configure(text=detalle,
                                       text_color="#00A765" if ok else "#FF5252")
        self.after(8000, lambda: self.telegram_status.configure(text=""))

    def reanudar_tras_freno(self):
        """Levanta el freno de riesgo guardado en state.json."""
        import json
        ruta = "state.json"
        if not os.path.exists(ruta):
            messagebox.showinfo("Reanudar", "No hay estado guardado.")
            return
        try:
            with open(ruta) as f:
                estado = json.load(f)
        except Exception as e:
            messagebox.showerror("Reanudar", f"No se pudo leer state.json: {e}")
            return
        if not estado.get("halted"):
            messagebox.showinfo("Reanudar", "El bot no está frenado.")
            return
        if not messagebox.askyesno(
                "Reanudar",
                f"El bot se frenó por:\n\n{estado.get('halt_reason', '(sin motivo)')}\n\n"
                "¿Levantar el freno?", icon='warning'):
            return
        estado["halted"] = False
        estado["halt_reason"] = ""
        estado["consecutive_losses"] = 0
        try:
            with open(ruta, "w") as f:
                json.dump(estado, f, indent=4)
            self.log_message("Freno de riesgo levantado manualmente.")
        except Exception as e:
            messagebox.showerror("Reanudar", f"No se pudo guardar: {e}")

    def procesar_cola_logs(self):
        try:
            while True:
                message = self.log_queue.get_nowait()
                self.log_message(message)
                if "Bucle del bot detenido." in message or "Finalizando el bot" in message:
                    self.start_button.configure(state="normal")
                    self.stop_button.configure(state="disabled")
                    self.status_label.configure(text="Estado: Detenido")
                    self.run_analysis_button.configure(state="normal")
                    self.set_config_state("normal")
        except queue.Empty:
            pass
        finally:
            self.after(100, self.procesar_cola_logs)

    def on_closing(self):
        if self.bot.bot_thread and self.bot.bot_thread.is_alive():
            if messagebox.askyesno("Salir", "El bot está corriendo. ¿Estás seguro de que "
                                            "quieres salir?", icon='warning'):
                self.detener_bot()
                self.destroy()
        else:
            self.destroy()

    def ejecutar_analisis(self):
        self.log_message("Ejecutando análisis...")
        self.run_analysis_button.configure(state="disabled")
        for widget in self.canvas_frame.winfo_children():
            widget.destroy()
        self.summary_text.configure(state='normal')
        self.summary_text.delete('1.0', tkinter.END)
        try:
            cfg = config.load_config(aplicar_entorno=False)
            archivo = config.trades_file(cfg)
            self.log_message(f"Analizando {archivo} "
                             f"({'testnet' if cfg.get('testnet') else 'real'})...")
            fig, summary = analizar_trades_para_gui(
                archivo, dark_mode=True,
                capital_inicial=float(cfg.get("usdt_amount") or 0))
            self.summary_text.insert(tkinter.END, summary)
            if fig:
                self.mostrar_grafico(fig)
                self.log_message("Análisis finalizado con éxito.")
            else:
                self.log_message(f"Aviso de análisis: {summary}")
        except Exception as e:
            error_msg = f"Ocurrió un error inesperado durante el análisis: {e}"
            self.log_message(error_msg)
            self.summary_text.insert(tkinter.END, error_msg)
        finally:
            self.summary_text.configure(state='disabled')
            if "Corriendo" not in self.status_label.cget("text"):
                self.run_analysis_button.configure(state="normal")

    def mostrar_grafico(self, fig):
        fig.set_facecolor("#1C1C1C")
        canvas = FigureCanvasTkAgg(fig, master=self.canvas_frame)
        canvas.draw()
        canvas.get_tk_widget().pack(side=tkinter.TOP, fill=tkinter.BOTH, expand=True)

    def log_message(self, message):
        self.log_area.configure(state='normal')
        self.log_area.insert(tkinter.END, message + '\n')
        self.log_area.configure(state='disabled')
        self.log_area.see(tkinter.END)


if __name__ == "__main__":
    app = App()
    app.mainloop()
