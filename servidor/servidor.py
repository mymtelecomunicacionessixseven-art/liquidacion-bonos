"""Servidor de datos compartidos de MYM (liquidación de bonos y descuentos de la quincena).

Guarda, por "espacio" (liquidacion, quincena), un solo documento ya cifrado en el navegador
(AES-GCM con la clave de la página): el servidor nunca ve nombres ni montos.

- GET  /api/salud                -> {"ok": true}
- GET  /api/datos/<espacio>      -> {"rev": n, "valor": "<cifrado>" | null, "ts": "..."}
- PUT  /api/datos/<espacio>      body {"base": n, "valor": "<cifrado>"} -> {"rev": n+1}
                                   409 {"rev": n} si otro equipo guardó antes (el navegador vuelve a leer y reintenta)

Cada pedido lleva la cabecera X-Llave (derivada de la clave en el navegador). El primer
guardado de un espacio fija su llave; después solo se acepta esa misma llave.
Solo biblioteca estándar. Variables: MYM_DB, MYM_PUERTO, MYM_ORIGENES, MYM_PRUEBA.
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = os.environ.get('MYM_DB', '/var/lib/mym-datos/datos.db')
PUERTO = int(os.environ.get('MYM_PUERTO', '8093'))
ORIGENES = [o.strip() for o in os.environ.get('MYM_ORIGENES', 'https://mymtelecomunicacionessixseven-art.github.io').split(',') if o.strip()]
PRUEBA = os.environ.get('MYM_PRUEBA') == '1'  # acepta también http://localhost y http://127.0.0.1
ESPACIOS = {'liquidacion', 'quincena'}
MAX_CUERPO = 30 * 1024 * 1024
CANDADO = threading.Lock()


def conexion():
    os.makedirs(os.path.dirname(DB) or '.', exist_ok=True)
    c = sqlite3.connect(DB)
    c.execute('CREATE TABLE IF NOT EXISTS datos (espacio TEXT PRIMARY KEY, rev INTEGER NOT NULL, valor TEXT, ts TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS llaves (espacio TEXT PRIMARY KEY, huella TEXT NOT NULL)')
    return c


def ahora():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class Manejador(BaseHTTPRequestHandler):
    server_version = 'mym-datos/1'

    def origen_ok(self):
        o = self.headers.get('Origin', '')
        if o in ORIGENES:
            return o
        if PRUEBA and re.match(r'^http://(localhost|127\.0\.0\.1)(:\d+)?$', o):
            return o
        return None

    def responder(self, codigo, obj):
        cuerpo = json.dumps(obj).encode('utf-8')
        self.send_response(codigo)
        o = self.origen_ok()
        if o:
            self.send_header('Access-Control-Allow-Origin', o)
            self.send_header('Vary', 'Origin')
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(cuerpo)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_OPTIONS(self):
        self.send_response(204)
        o = self.origen_ok()
        if o:
            self.send_header('Access-Control-Allow-Origin', o)
            self.send_header('Access-Control-Allow-Methods', 'GET, PUT, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Llave')
            self.send_header('Access-Control-Max-Age', '86400')
            self.send_header('Vary', 'Origin')
        self.end_headers()

    def espacio(self):
        m = re.match(r'^/api/datos/([a-z]+)$', self.path.split('?')[0])
        return m.group(1) if m and m.group(1) in ESPACIOS else None

    def llave_ok(self, c, esp, fijar=False):
        llave = self.headers.get('X-Llave', '')
        if not re.match(r'^[0-9a-f]{64}$', llave):
            return False
        huella = hashlib.sha256(llave.encode()).hexdigest()
        fila = c.execute('SELECT huella FROM llaves WHERE espacio=?', (esp,)).fetchone()
        if fila is None:
            if fijar:
                c.execute('INSERT INTO llaves (espacio, huella) VALUES (?, ?)', (esp, huella))
                return True
            return None  # espacio sin llave todavía
        return hmac.compare_digest(fila[0], huella)

    def do_GET(self):
        ruta = self.path.split('?')[0]
        if ruta == '/api/salud':
            return self.responder(200, {'ok': True, 'servicio': 'mym-datos'})
        esp = self.espacio()
        if not esp:
            return self.responder(404, {'error': 'no existe'})
        with CANDADO:
            c = conexion()
            try:
                ok = self.llave_ok(c, esp)
                if ok is None:
                    return self.responder(200, {'rev': 0, 'valor': None, 'ts': None})
                if not ok:
                    return self.responder(403, {'error': 'llave'})
                fila = c.execute('SELECT rev, valor, ts FROM datos WHERE espacio=?', (esp,)).fetchone()
                rev, valor, ts = fila if fila else (0, None, None)
                return self.responder(200, {'rev': rev, 'valor': valor, 'ts': ts})
            finally:
                c.close()

    def do_PUT(self):
        esp = self.espacio()
        if not esp:
            return self.responder(404, {'error': 'no existe'})
        largo = int(self.headers.get('Content-Length') or 0)
        if largo <= 0 or largo > MAX_CUERPO:
            return self.responder(413, {'error': 'tamaño'})
        try:
            cuerpo = json.loads(self.rfile.read(largo))
            base, valor = int(cuerpo['base']), cuerpo['valor']
            assert isinstance(valor, str) and valor
        except Exception:
            return self.responder(400, {'error': 'formato'})
        with CANDADO:
            c = conexion()
            try:
                if not self.llave_ok(c, esp, fijar=True):
                    return self.responder(403, {'error': 'llave'})
                fila = c.execute('SELECT rev FROM datos WHERE espacio=?', (esp,)).fetchone()
                rev = fila[0] if fila else 0
                if base != rev:
                    c.commit()
                    return self.responder(409, {'rev': rev})
                c.execute('INSERT INTO datos (espacio, rev, valor, ts) VALUES (?, ?, ?, ?) '
                          'ON CONFLICT(espacio) DO UPDATE SET rev=excluded.rev, valor=excluded.valor, ts=excluded.ts',
                          (esp, rev + 1, valor, ahora()))
                c.commit()
                return self.responder(200, {'rev': rev + 1})
            finally:
                c.close()

    def log_message(self, fmt, *args):
        print('%s %s' % (self.address_string(), fmt % args), flush=True)


if __name__ == '__main__':
    print(f'mym-datos escuchando en 127.0.0.1:{PUERTO} · base {DB}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', PUERTO), Manejador).serve_forever()
