import os
import re
import time
import json
import hashlib
import smtplib
import sqlite3
import threading
from datetime import datetime, time as dt_time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from zoneinfo import ZoneInfo

import requests
import feedparser
import streamlit as st
from bs4 import BeautifulSoup

# ==========================================
# CONFIGURACIÓN INICIAL Y ZONAS HORARIAS
# ==========================================
ET_TZ = ZoneInfo("America/New_York")
COL_TZ = ZoneInfo("America/Bogota")
DB_PATH = "alertas_bolsa.db"
CONFIG_PATH = "config_usuario.json"

DEFAULT_TICKERS = [
    "META", "TSLA", "PLTR", "AAPL", "MRNA", "MU", "AMD", "NVDA",
    "AVGO", "QCOM", "NFLX", "ANT", "GOOGL", "MSFT", "BAC", "AMZN"
]

HEADERS_WEB = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

HEADERS_SEC = {
    "User-Agent": "RadarBolsaPersonal contacto@radarbolsa.local",
    "Accept-Encoding": "gzip, deflate",
}

KEYWORDS_ALCISTAS = [
    "merger", "acquisition", "buyout", "deal reached", "partnership",
    "approval", "fda approves", "clearance", "upgrade", "raises price target",
    "beats", "beat expectations", "raises guidance", "boosts outlook",
    "buyback", "share repurchase", "stock split", "dividend increase",
    "contract", "wins deal", "breakthrough"
]

KEYWORDS_BAJISTAS = [
    "talks collapse", "merger terminated", "deal off", "cancels", "terminated",
    "sec investigation", "doj", "antitrust", "lawsuit", "subpoena", "probe",
    "export ban", "export restriction", "sanctions", "recall", "halted",
    "downgrade", "cuts price target", "misses", "cuts guidance", "lowers outlook",
    "offering", "dilution", "lock-up expiration", "lockup expiration", "resigns", "steps down"
]

KEYWORDS_VOLATILIDAD = [
    "spacex", "earnings", "quarterly results", "8-k", "restructuring",
    "ceo", "cfo", "spin-off", "spinoff", "guidance", "tariff", "fed ", "cpi"
]

RUIDO_EXCLUIR = [
    "stocks to buy", "stocks to watch", "top stocks", "best stocks",
    "3 reasons", "5 reasons", "7 stocks", "here's why", "what you need to know",
    "motley fool", "zacks rank", "dividend aristocrats", "millionaire"
]

def init_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS noticias (
            id_hash TEXT PRIMARY KEY,
            ticker TEXT,
            titulo TEXT,
            fuente TEXT,
            url TEXT,
            impacto TEXT,
            direccion TEXT,
            sesion TEXT,
            hora_et TEXT,
            hora_col TEXT,
            enviado_email INTEGER DEFAULT 0,
            timestamp_guardado REAL
        )
    """)
    conn.commit()
    conn.close()

def guardar_noticia(item):
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    c = conn.cursor()
    c.execute("SELECT id_hash FROM noticias WHERE id_hash = ?", (item["id_hash"],))
    existe = c.fetchone()
    if existe:
        conn.close()
        return False
    c.execute("""
        INSERT INTO noticias (
            id_hash, ticker, titulo, fuente, url, impacto, direccion,
            sesion, hora_et, hora_col, enviado_email, timestamp_guardado
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item["id_hash"], item["ticker"], item["titulo"], item["fuente"],
        item["url"], item["impacto"], item["direccion"], item["sesion"],
        item["hora_et"], item["hora_col"], 0, time.time()
    ))
    conn.commit()
    conn.close()
    return True

def marcar_email_enviado(id_hash):
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    c = conn.cursor()
    c.execute("UPDATE noticias SET enviado_email = 1 WHERE id_hash = ?", (id_hash,))
    conn.commit()
    conn.close()

def obtener_noticias_db(limit=150):
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM noticias ORDER BY timestamp_guardado DESC LIMIT ?", (limit,))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows

def cargar_config():
    # Lee primero desde los Secrets privados de Streamlit Cloud si existen
    gmail_secret = ""
    pass_secret = ""
    try:
        gmail_secret = st.secrets.get("GMAIL_USER", "")
        pass_secret = st.secrets.get("GMAIL_PASS", "")
    except Exception:
        pass

    base = {
        "gmail_user": gmail_secret,
        "gmail_pass": pass_secret,
        "email_dest": gmail_secret,
        "tickers": DEFAULT_TICKERS,
        "activo": True,
        "solo_pre_y_regular": True
    }
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                guardado = json.load(f)
                base.update({k: v for k, v in guardado.items() if v != ""})
        except Exception:
            pass
    return base

def guardar_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)

def obtener_sesion_actual():
    ahora_et = datetime.now(ET_TZ)
    ahora_col = datetime.now(COL_TZ)
    hora = ahora_et.time()

    if ahora_et.weekday() >= 5:
        sesion = "Fin de Semana"
    elif dt_time(4, 0) <= hora < dt_time(9, 30):
        sesion = "Pre-Market"
    elif dt_time(9, 30) <= hora <= dt_time(16, 0):
        sesion = "Sesión Regular"
    elif dt_time(16, 0) < hora <= dt_time(20, 0):
        sesion = "After-Hours"
    else:
        sesion = "Fuera de Horario"

    return sesion, ahora_et.strftime("%H:%M:%S ET"), ahora_col.strftime("%H:%M:%S COL")

def clasificar_noticia(titulo, fuente=""):
    t_lower = titulo.lower()
    for ruido in RUIDO_EXCLUIR:
        if ruido in t_lower:
            return "RUIDO", "NEUTRAL"
    if "SEC 8-K" in fuente:
        return "ALTO IMPACTO", "VOLATILIDAD"

    hits_alcistas = [k for k in KEYWORDS_ALCISTAS if k in t_lower]
    hits_bajistas = [k for k in KEYWORDS_BAJISTAS if k in t_lower]
    hits_volatilidad = [k for k in KEYWORDS_VOLATILIDAD if k in t_lower]

    if hits_bajistas:
        return "ALTO IMPACTO", "BAJISTA"
    if hits_alcistas:
        return "ALTO IMPACTO", "ALCISTA"
    if hits_volatilidad:
        return "ALTO IMPACTO", "VOLATILIDAD"
    return "IMPACTO MEDIO", "NEUTRAL"

def enviar_correo_alerta(cfg, item, es_prueba=False):
    user = cfg.get("gmail_user", "").strip()
    pwd = cfg.get("gmail_pass", "").replace(" ", "").strip()
    dest = cfg.get("email_dest", "").strip() or user

    if not user or not pwd:
        return False, "Falta configurar tu correo Gmail o la contraseña de aplicación."

    try:
        msg = MIMEMultipart("alternative")
        if es_prueba:
            msg["Subject"] = "[PRUEBA EXITOSA] Radar de Opciones Conectado a Gmail"
        else:
            msg["Subject"] = f"[ALERTA {item['ticker']}] {item['direccion']} | {item['titulo'][:75]}"

        msg["From"] = user
        msg["To"] = dest
        color_badge = "#ef4444" if item["direccion"] == "BAJISTA" else ("#22c55e" if item["direccion"] == "ALCISTA" else "#f59e0b")

        html = f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; border: 1px solid #e5e7eb; border-radius: 10px; padding: 20px;">
            <div style="display: inline-block; background-color: {color_badge}; color: white; padding: 5px 12px; border-radius: 6px; font-weight: bold; font-size: 13px;">
                {item['ticker']} • {item['direccion']} • {item['impacto']}
            </div>
            <h2 style="color: #111827; margin-top: 14px; font-size: 19px;">{item['titulo']}</h2>
            <p style="color: #4b5563; font-size: 14px; line-height: 1.5;">
                <strong>Fuente:</strong> {item['fuente']}<br>
                <strong>Sesión de Mercado:</strong> {item['sesion']}<br>
                <strong>Hora detectada:</strong> {item['hora_col']} (Colombia) / {item['hora_et']} (Nueva York)
            </p>
            <a href="{item['url']}" style="display: inline-block; background-color: #2563eb; color: white; text-decoration: none; padding: 10px 18px; border-radius: 6px; font-weight: bold; margin-top: 10px;">
                Leer noticia completa →
            </a>
        </div>
        """
        msg.attach(MIMEText(html, "html"))

        with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(user, pwd)
        server.sendmail(user, dest, msg.as_string())
    return True, "Correo enviado correctamente"
    except Exception as e:
        return False, str(e)

def obtener_cik_map():
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=HEADERS_SEC, timeout=10)
        if r.status_code == 200:
            data = r.json()
            return {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in data.values()}
    except Exception:
        pass
    return {}

CIK_MAP = obtener_cik_map()

def escanear_yahoo_rss(ticker):
    resultados = []
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"
    try:
        feed = feedparser.parse(url)
        for entry in feed.entries[:8]:
            titulo = entry.get("title", "").strip()
            link = entry.get("link", "").strip()
            if titulo and link:
                etiqueta = "TSLA / SpaceX" if "spacex" in titulo.lower() else ticker
                resultados.append((etiqueta, titulo, "Yahoo Finance", link))
    except Exception:
        pass
    return resultados

def escanear_finviz(ticker):
    resultados = []
    url = f"https://finviz.com/quote.ashx?t={ticker}"
    try:
        r = requests.get(url, headers=HEADERS_WEB, timeout=8)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            tabla = soup.find("table", id="news-table")
            if tabla:
                for row in tabla.find_all("tr")[:8]:
                    enlace = row.find("a")
                    span = row.find("span")
                    if enlace:
                        titulo = enlace.text.strip()
                        link = enlace.get("href", "")
                        fuente_txt = span.text.strip("()") if span else "Finviz"
                        etiqueta = "TSLA / SpaceX" if "spacex" in titulo.lower() else ticker
                        resultados.append((etiqueta, titulo, f"Finviz ({fuente_txt})", link))
    except Exception:
        pass
    return resultados

def escanear_sec_8k(ticker):
    resultados = []
    cik = CIK_MAP.get(ticker.upper())
    if not cik:
        return resultados
    url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=8-K&owner=exclude&count=3&output=atom"
    try:
        r = requests.get(url, headers=HEADERS_SEC, timeout=8)
        if r.status_code == 200:
            feed = feedparser.parse(r.text)
            for entry in feed.entries[:2]:
                titulo = f"Reporte Oficial SEC Form 8-K: {entry.get('title', '')}"
                link = entry.get("link", "")
                resultados.append((ticker, titulo, "SEC 8-K Oficial", link))
    except Exception:
        pass
    return resultados

@st.cache_data(ttl=3600)
def consultar_optionslam(ticker):
    url = f"https://www.optionslam.com/earnings/stocks/{ticker}"
    try:
        r = requests.get(url, headers=HEADERS_WEB, timeout=8)
        if r.status_code == 200:
            texto = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
            match_fecha = re.search(r"Next Earnings Date[:\s]+([A-Za-z0-9,\s\-]+)", texto)
            match_move = re.search(r"Implied Move[:\s]+([\d\.]+%)", texto)
            fecha = match_fecha.group(1)[:22].strip() if match_fecha else "Ver en enlace"
            move = match_move.group(1) if match_move else "N/D"
            return {"fecha": fecha, "move": move, "url": url}
    except Exception:
        pass
    return {"fecha": "Consultar", "move": "N/D", "url": url}

def ciclo_monitoreo():
    while True:
        cfg = cargar_config()
        if cfg.get("activo", True):
            tickers = cfg.get("tickers", DEFAULT_TICKERS)
            sesion, hora_et, hora_col = obtener_sesion_actual()

            for tk in tickers:
                noticias_brutas = []
                noticias_brutas.extend(escanear_yahoo_rss(tk))
                noticias_brutas.extend(escanear_finviz(tk))
                noticias_brutas.extend(escanear_sec_8k(tk))

                for etiqueta_tk, titulo, fuente, url in noticias_brutas:
                    impacto, direccion = clasificar_noticia(titulo, fuente)
                    if impacto == "RUIDO":
                        continue

                    id_hash = hashlib.md5(f"{etiqueta_tk}_{titulo.lower()}".encode()).hexdigest()
                    item = {
                        "id_hash": id_hash,
                        "ticker": etiqueta_tk,
                        "titulo": titulo,
                        "fuente": fuente,
                        "url": url,
                        "impacto": impacto,
                        "direccion": direccion,
                        "sesion": sesion,
                        "hora_et": hora_et,
                        "hora_col": hora_col
                    }

                    es_nueva = guardar_noticia(item)
                    if es_nueva and impacto == "ALTO IMPACTO":
                        if cfg.get("solo_pre_y_regular", True) and sesion not in ["Pre-Market", "Sesión Regular"]:
                            continue
                        ok, _ = enviar_correo_alerta(cfg, item)
                        if ok:
                            marcar_email_enviado(id_hash)
                time.sleep(0.4)
        time.sleep(25)

@st.cache_resource
def iniciar_worker_unico():
    init_db()
    hilo = threading.Thread(target=ciclo_monitoreo, daemon=True)
    hilo.start()
    return True

st.set_page_config(page_title="Radar de Catalizadores | Opciones", page_icon="📡", layout="wide")
iniciar_worker_unico()
cfg = cargar_config()

with st.sidebar:
    st.header("⚙️ Configuración de Alertas")
    activo = st.toggle("Monitor en tiempo real activo", value=cfg.get("activo", True))
    solo_horario = st.checkbox("Alertas Gmail solo en Pre-Market y Regular", value=cfg.get("solo_pre_y_regular", True))

    st.subheader("📧 Notificaciones Gmail")
    gmail_user = st.text_input("Tu correo Gmail", value=cfg.get("gmail_user", ""), placeholder="tucorreo@gmail.com")
    gmail_pass = st.text_input("Contraseña de aplicación (16 letras)", value=cfg.get("gmail_pass", ""), type="password")
    email_dest = st.text_input("Correo receptor (opcional)", value=cfg.get("email_dest", ""), placeholder="Mismo correo si lo dejas vacío")

    st.subheader("📋 Acciones Vigiladas")
    tickers_txt = st.text_area(
        "Edita tus tickers separados por coma:",
        value=", ".join(cfg.get("tickers", DEFAULT_TICKERS)),
        height=100
    )

    col_b1, col_b2 = st.columns(2)
    with col_b1:
        if st.button("💾 Guardar", use_container_width=True):
            lista_limpia = [t.strip().upper() for t in tickers_txt.split(",") if t.strip()]
            cfg.update({
                "activo": activo,
                "solo_pre_y_regular": solo_horario,
                "gmail_user": gmail_user,
                "gmail_pass": gmail_pass,
                "email_dest": email_dest,
                "tickers": lista_limpia
            })
            guardar_config(cfg)
            st.success("Guardado")

    with col_b2:
        if st.button("✉️ Probar Gmail", use_container_width=True):
            cfg_temp = {
                "gmail_user": gmail_user,
                "gmail_pass": gmail_pass,
                "email_dest": email_dest
            }
            item_prueba = {
                "ticker": "TSLA / SpaceX",
                "direccion": "VOLATILIDAD",
                "impacto": "ALTO IMPACTO",
                "titulo": "Prueba de conexión exitosa del Radar de Opciones en tiempo real",
                "fuente": "Nube Streamlit",
                "sesion": obtener_sesion_actual()[0],
                "hora_col": obtener_sesion_actual()[2],
                "hora_et": obtener_sesion_actual()[1],
                "url": "https://finance.yahoo.com"
            }
            ok, msg_res = enviar_correo_alerta(cfg_temp, item_prueba, es_prueba=True)
            if ok:
                st.success("¡Correo enviado! Revisa tu bandeja.")
            else:
                st.error(f"Error: {msg_res}")

sesion_actual, h_et, h_col = obtener_sesion_actual()
st.title("📡 Radar de Catalizadores en Tiempo Real (Opciones)")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Estado del Mercado", sesion_actual)
c2.metric("Hora Colombia", h_col)
c3.metric("Hora Nueva York", h_et)
c4.metric("Frecuencia Escaneo", "Cada 25 seg")

st.divider()

f1, f2, f3 = st.columns([2, 2, 1])
with f1:
    filtro_tk = st.selectbox("Filtrar por Acción:", ["TODAS"] + cfg.get("tickers", DEFAULT_TICKERS) + ["TSLA / SpaceX"])
with f2:
    filtro_imp = st.selectbox("Nivel de Impacto:", ["SOLO ALTO IMPACTO", "TODOS (Alto y Medio)"])
with f3:
    if st.button("🔄 Actualizar vista", use_container_width=True):
        st.rerun()

if filtro_tk not in ["TODAS", "TSLA / SpaceX"]:
    info_os = consultar_optionslam(filtro_tk)
    st.info(f"📊 **OptionSlam ({filtro_tk}):** Próximos Earnings: **{info_os['fecha']}** | Movimiento Implícito: **{info_os['move']}** — [Ver cadena en OptionSlam]({info_os['url']})")

noticias = obtener_noticias_db(200)
mostradas = 0

for n in noticias:
    if filtro_tk != "TODAS" and n["ticker"] != filtro_tk:
        continue
    if filtro_imp == "SOLO ALTO IMPACTO" and n["impacto"] != "ALTO IMPACTO":
        continue

    mostradas += 1
    icono = "🔴" if n["direccion"] == "BAJISTA" else ("🟢" if n["direccion"] == "ALCISTA" else "🟡")
    email_tag = " | ✉️ Correo enviado" if n["enviado_email"] == 1 else ""

    with st.container(border=True):
        st.markdown(f"**{icono} `{n['ticker']}` — {n['direccion']} ({n['impacto']})** • *{n['sesion']}* • `{n['hora_col']}` (`{n['hora_et']}`){email_tag}")
        st.markdown(f"### [{n['titulo']}]({n['url']})")
        st.caption(f"Fuente: {n['fuente']}")

if mostradas == 0:
    st.warning("Escaneando fuentes en segundo plano... Espera 20 segundos y haz clic en 'Actualizar vista' para ver las primeras noticias cargadas.")
