# notifier.py
"""Envío de alertas a Telegram.

Reglas de diseño:
- Nunca puede tumbar al bot: cualquier fallo de red o de configuración se
  registra y se sigue operando. Una alerta perdida es molesta; un bot caído
  por culpa del notificador es peor.
- Deduplica por clave: sin esto, "posición sin stop" se enviaría una vez por
  ciclo, o sea cada 60 segundos.
"""
import time

NIVELES = {
    "info": "",
    "ok": "[OK] ",
    "warn": "[AVISO] ",
    "alert": "[ALERTA] ",
}

TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"


class Notifier:
    """Manda avisos a Telegram si está configurado; si no, sólo los registra."""

    def __init__(self, cfg=None, log=print):
        cfg = cfg or {}
        self.token = (cfg.get("notify_telegram_token") or "").strip()
        self.chat_id = (cfg.get("notify_telegram_chat_id") or "").strip()
        self.activo = bool(cfg.get("notify_enabled", True)) and bool(self.token and self.chat_id)
        self.log = log
        # Que un aviso de la simulación no se confunda con plata de verdad.
        self.etiqueta = "[SIMULADO] " if cfg.get("simulado") else ""
        self._ultimo = {}

    @property
    def configurado(self):
        return bool(self.token and self.chat_id)

    def send(self, texto, clave=None, nivel="info", cooldown=900):
        """Envía un aviso. `clave` + `cooldown` evitan repetir lo mismo.

        Devuelve True si se envió, False si se omitió o falló."""
        prefijo = NIVELES.get(nivel, "")
        mensaje = f"{self.etiqueta}{prefijo}{texto}"

        if clave is not None:
            ahora = time.time()
            previo = self._ultimo.get(clave, 0.0)
            if ahora - previo < cooldown:
                return False
            self._ultimo[clave] = ahora

        if not self.activo:
            self.log(f"(sin Telegram) {mensaje}")
            return False

        try:
            import requests  # ya viene con python-binance
            respuesta = requests.post(
                TELEGRAM_URL.format(token=self.token),
                json={"chat_id": self.chat_id, "text": mensaje,
                      "disable_web_page_preview": True},
                timeout=10)
            if respuesta.status_code != 200:
                self.log(f"Telegram respondió {respuesta.status_code}: {respuesta.text[:200]}")
                return False
            return True
        except Exception as e:
            # Nunca propagar: el bot tiene que seguir operando.
            self.log(f"No se pudo enviar la alerta ({e}). Mensaje: {mensaje}")
            return False

    def probar(self):
        """Manda un mensaje de prueba. Devuelve (ok, detalle)."""
        if not self.configurado:
            return False, ("Faltan notify_telegram_token o notify_telegram_chat_id. "
                           "Creá un bot con @BotFather y obtené tu chat_id con @userinfobot.")
        activo_previo = self.activo
        self.activo = True
        try:
            ok = self.send("Prueba de conexión desde el bot de trading.", nivel="ok")
        finally:
            self.activo = activo_previo
        return ok, ("Mensaje enviado." if ok else "No se pudo enviar. Revisá el token y el chat_id.")


if __name__ == "__main__":
    import sys
    from config import load_config
    n = Notifier(load_config())
    ok, detalle = n.probar()
    print(detalle)
    sys.exit(0 if ok else 1)
