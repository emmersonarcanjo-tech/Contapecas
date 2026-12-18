#!/usr/bin/env python3
"""Previsão de motoboys do dia — Tili Pizzaria + Tili Sushi (só leitura no ALIV).

Roda às 08:00 (America/Bahia) e recomenda quantos motoboys chamar HOJE, com uma
faixa (ex.: 9 a 10) e o porquê em duas linhas.

Método (dias de comparação = mesmo dia da semana nas últimas 4 semanas + mesmo
dia do mês passado), janela 16:00–00:00 de cada dia:
  • Pizzaria: pedidos de delivery por hora (audit, cancelados fora).
  • Sushi: entregas por hora (audit do login do Sushi; mesmos motoboys).
  • Motoboys: quem trabalhou no dia (drivers-report, 3+ entregas, gerentes fora) e,
    por hora, quantos levaram pedido criado naquela hora (motoboy do audit, Pizzaria + Sushi).
  • Tempos da Pizzaria (operation-monitor): rua média, vida média e quantas
    entregas passaram de 45 min (janelas divididas até isolar cada pedido).
  • Pico = hora com mais entregas (Pizzaria + Sushi). Entregas por motoboy por
    hora no pico = entregas da hora ÷ motoboys em turno nessa hora.
  • Dia "estourado" = mais de 10% das entregas acima de 45 min ou vida média > 45.
  • Capacidade segura = o maior entre 6,0 entregas/motoboy/h (o que funcionou em 08/10/2026)
    e o ritmo de um dia que NÃO estourou e teve movimento parecido (pico ≥75% do previsto).
  • Dia do mês passado fora do padrão (pico fora de 1/1,5–1,5× as semanas, ou rua > 60 min) não entra. Recomendação = pico previsto ÷ capacidade, arredondado em
    faixa; nunca abaixo do nº de motoboys de um dia que estourou com movimento parecido.
  • Limite de entregas por saída (MAX_POR_SAIDA, hoje desligado): ritmo máximo = N × 60 ÷ (2 × rua média + 5 min);
    vale o menor entre esse e o ritmo dos dias sem atraso.
  • Ajustes: feriado/data forte (+20%), véspera (+15%), promoção (+10%,
    monitor/assets/promocoes.json). Dias da base que eram feriado/véspera/promo
    são descontados do ajuste antes de entrar na média.
  • Chuva (17h–00h): Open-Meteo (ECMWF, GFS, ICON), MET Norway e a previsão oficial do aeroporto de
    Porto Seguro (TAF SBPS); tempo agora pelo METAR SBPS: a recomendação principal fica
    normal; se 2 ou mais modelos preveem chuva, mostra à parte "+2 a 3 motoboys". Só 1 modelo
    ou chance ≥40% = "se chover, +2 a 3".
  • Chuva no histórico (06/12/2026): dia de comparação em que choveu de 16h a 00h (aeroporto de Porto
    Seguro, METAR, + histórico do Open-Meteo) fica FORA da conta, desde que sobrem 2 semanas secas.
    Sábado de chuva vende bem mais (05/12: +23% no pico, +37% no dia) e inflava o sábado seguinte.
  • Alerta se algum dia dos últimos 7 teve atraso.

Uso:
  python3 monitor/previsao_motoboys.py                  # hoje, imprime e NÃO envia
  python3 monitor/previsao_motoboys.py --data 2026-11-08
  python3 monitor/previsao_motoboys.py --painel p.png   # gera o painel em PNG, sem enviar
  python3 monitor/previsao_motoboys.py --whatsapp       # vertical para JOSUE e CAMILO; largo (iPad) para EMERSON
  python3 monitor/previsao_motoboys.py --promo          # força "tem promoção hoje"

Códigos de saída: 0 ok · 1 erro no ALIV · 2 faltam ALIV_USER/ALIV_PASS ·
3 previsão ok, mas nenhum WhatsApp enviado (a Rotina só registra a falha; nada vai por e-mail).
Não grava nada em arquivo e não mostra nomes, CPF ou CNPJ: só números.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import Aliv, AlivError, TZ, lista_pedidos, num, parse_dt  # noqa: E402

import http.client  # noqa: E402


class AlivResiliente(Aliv):
    """Aliv que tenta de novo quando a conexão cai (10/11/2026: o ALIV fechou a conexão sem responder
    no meio da coleta e a previsão inteira não saiu). Só leitura, como o Aliv."""
    ESPERAS = (3, 8, 15, 30, 45, 60)

    def _tenta(self, f, *a, **k):
        for i, espera in enumerate((0,) + self.ESPERAS):
            time.sleep(espera)
            try:
                return f(*a, **k)
            except (OSError, http.client.HTTPException) as e:
                if i == len(self.ESPERAS):
                    raise AlivError(f"ALIV não respondeu depois de {i + 1} tentativas: {e}") from e
                print(f"aviso: ALIV caiu ({type(e).__name__}); tentando de novo em {self.ESPERAS[i]}s",
                      file=sys.stderr)
            except AlivError as e:
                # 06/12/2026: o ALIV passou a recusar com HTTP 429 ("Muitas consultas seguidas da mesma
                # tela", retry_after 30) e a previsão inteira não saía. Espera e tenta de novo.
                if "HTTP 429" not in str(e) or i == len(self.ESPERAS):
                    raise
                print(f"aviso: ALIV pediu para esperar (429); tentando de novo em {self.ESPERAS[i]}s",
                      file=sys.stderr)

    def login(self) -> None:
        self._tenta(super().login)

    def get(self, path: str, params: dict | None = None):
        return self._tenta(super().get, path, params)

# ---------------------------------------------------------------- parâmetros
HORA_INI, HORA_FIM = 16, 24          # janela analisada: 16:00 até 00:00
LIMITE_MIN = 45                      # entrega acima disso = atrasada
LIMITE_ATRASO_PCT = 0.10             # dia "estourado": >10% acima de 45 min...
LIMITE_VIDA_MEDIA = 45               # ...ou vida média acima de 45 min
PESOS = [0.35, 0.25, 0.15, 0.10]     # semanas -1, -2, -3, -4
PESO_MES = 0.15                      # mesmo dia do mês passado
AJ_FERIADO, AJ_VESPERA, AJ_PROMO = 1.20, 1.15, 1.10
CAPACIDADE_PADRAO = 6.0              # entregas/motoboy/hora sem atraso quando nenhum dia serve de base
                                     # (08/10/2026: 6,1 no pico, saindo com 3–4 entregas, vida 30 min)
CAPACIDADE_MIN = 4.0                 # nunca supor menos que isso (evita chamar motoboy demais)
MOVIMENTO_MIN = 0.75                 # dia "no tempo" só mede o ritmo se o pico dele for ≥75% do previsto:
                                     # dia fraco não mostra quanto o motoboy aguenta (09/11/2026)
MAX_POR_SAIDA = None                 # limite de entregas por saída (ex.: 2). Desligado: Emerson (08/11/2026)
                                     # preferiu o ritmo real do ALIV e acompanhar 30 dias antes de limitar.
ESPERA_LOJA = 5                      # min na loja entre uma saída e outra (pegar o pedido)
RUA_PADRAO = 15.0                    # min de rua, se o ALIV não trouxer
GERENTES = [{"thiago", "camilo"}, {"josue", "ruas"}]   # logins de gerente no ALIV (qualquer ordem)
MIN_ENTREGAS = 3                     # menos que isso no dia = não conta como motoboy do dia
DESTINOS = ("WHATSAPP_EMERSON", "WHATSAPP_JOSUE", "WHATSAPP_CAMILO")
# Chuva (Open-Meteo, sem chave): 3 modelos independentes; só conta como chuva "certa" se 2 concordarem.
CHUVA_LAT, CHUVA_LON = -16.4497, -39.0647          # Porto Seguro
CHUVA_MODELOS = {"ecmwf_ifs025": "Europeu (ECMWF)", "gfs_seamless": "Americano (GFS)",
                 "icon_seamless": "Alemão (ICON)"}
CHUVA_HORAS = range(17, 24)                        # horário que importa para a entrega
CHUVA_PROB, CHUVA_MM_HORA, CHUVA_MM_TOTAL = 60, 0.5, 2.0   # modelo "vê chuva": hora com ≥60% e ≥0,5 mm, ou ≥2 mm no total
CHUVA_FORTE_MM = 5.0                               # chuva forte: mediana dos modelos ≥5 mm na noite
EXTRA_CHUVA, EXTRA_CHUVA_FORTE = 2, 3              # motoboys a mais (Emerson, 08/11/2026)
# Chuva no passado (dias de comparação). "Choveu" = 2+ leituras de chuva no aeroporto de 16h a 00h, ou
# 1 leitura com ≥2 mm no histórico do Open-Meteo, ou ≥5 mm no histórico mesmo sem leitura do aeroporto.
CHUVA_HIST_LEITURAS, CHUVA_HIST_MM, CHUVA_HIST_MM_SO = 2, 2.0, 5.0
CHUVA_HIST_MIN_SECOS = 2                           # só tira o dia de chuva se sobrarem 2 semanas secas
PROMO_ARQ = Path(__file__).resolve().parent / "assets" / "promocoes.json"
DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
DIAS_CURTO = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


# ---------------------------------------------------------------- calendário
def pascoa(ano: int) -> date:
    a, b, c = ano % 19, ano // 100, ano % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    return date(ano, mes, (h + l - 7 * m + 114) % 31 + 1)


def feriados(ano: int) -> dict[date, str]:
    p = pascoa(ano)
    f = {date(ano, 1, 1): "Ano Novo", date(ano, 4, 21): "Tiradentes", date(ano, 5, 1): "Dia do Trabalho",
         date(ano, 7, 2): "Independência da Bahia", date(ano, 9, 7): "Independência",
         date(ano, 10, 12): "N. Sra. Aparecida", date(ano, 11, 2): "Finados",
         date(ano, 11, 15): "Proclamação da República", date(ano, 11, 20): "Consciência Negra",
         date(ano, 12, 25): "Natal",
         p - timedelta(days=48): "Carnaval", p - timedelta(days=47): "Carnaval",
         p - timedelta(days=2): "Sexta-feira Santa", p + timedelta(days=60): "Corpus Christi"}
    # datas fortes para delivery (não são feriado, mas o movimento sobe)
    maio = date(ano, 5, 1)
    f[maio + timedelta(days=(6 - maio.weekday()) % 7 + 7)] = "Dia das Mães"
    ago = date(ano, 8, 1)
    f[ago + timedelta(days=(6 - ago.weekday()) % 7 + 7)] = "Dia dos Pais"
    f[date(ano, 6, 12)] = "Dia dos Namorados"
    for extra in promocoes().get("feriados_extra", []):        # ex.: feriado municipal
        try:
            d = date.fromisoformat(extra["data"])
            if d.year == ano:
                f[d] = extra.get("nome", "feriado")
        except (KeyError, ValueError, TypeError):
            pass
    return f


def promocoes() -> dict:
    """monitor/assets/promocoes.json: {"dias_semana": ["quarta"], "datas": ["2026-11-11"],
    "feriados_extra": [{"data": "2026-12-08", "nome": "..."}]}. Sem arquivo = sem promoção."""
    try:
        return json.loads(PROMO_ARQ.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def tem_promo(d: date) -> bool:
    p = promocoes()
    return d.isoformat() in p.get("datas", []) or DIAS[d.weekday()] in [str(x).lower() for x in p.get("dias_semana", [])]


def contexto(d: date, forcar_promo: bool) -> tuple[float, list[str]]:
    fer = {**feriados(d.year), **feriados(d.year + 1)}
    fator, motivos = 1.0, []
    if d in fer:
        fator *= AJ_FERIADO
        motivos.append(f"{fer[d]} hoje (+{round((AJ_FERIADO - 1) * 100)}%)")
    elif d + timedelta(days=1) in fer or d.month == 12 and d.day in (24, 31):
        nome = fer.get(d + timedelta(days=1), "Natal/Ano Novo")
        fator *= AJ_VESPERA
        motivos.append(f"véspera de {nome} (+{round((AJ_VESPERA - 1) * 100)}%)")
    if forcar_promo or tem_promo(d):
        fator *= AJ_PROMO
        motivos.append(f"promoção hoje (+{round((AJ_PROMO - 1) * 100)}%)")
    return fator, motivos


def _get_json(url: str, tentativas=(0, 10, 30)) -> tuple[dict | list | None, str]:
    erro = ""
    for espera in tentativas:                   # serviços gratuitos às vezes respondem 429 (muitos pedidos)
        time.sleep(espera)
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "tili-previsao/1.0 github.com/emmersonarcanjo-tech/contapecas"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode()), ""
        except Exception as e:
            erro = str(e)[:120]
    return None, erro


def _modelo(nome: str, prob: dict, mm: dict) -> dict:
    """prob/mm: {hora: valor}. O modelo "vê chuva" se tem hora com ≥60% e ≥0,5 mm (sem probabilidade:
    só ≥0,5 mm) ou ≥2 mm na noite."""
    chuvosas = [h for h in CHUVA_HORAS if mm.get(h, 0) >= CHUVA_MM_HORA and (not prob or prob.get(h, 0) >= CHUVA_PROB)]
    total = sum(mm.get(h, 0) for h in CHUVA_HORAS)
    return {"ve_chuva": bool(chuvosas) or total >= CHUVA_MM_TOTAL, "mm": total,
            "prob_max": max([prob.get(h, 0) for h in CHUVA_HORAS] or [0]) if prob else None,
            "horas": chuvosas, "prob": prob}


def previsao_chuva(hoje: date) -> dict:
    """Previsão de chuva para 17h–00h em Porto Seguro. Fontes: Open-Meteo (ECMWF, GFS, ICON) e
    MET Norway (reserva). status: forte · chuva · possível · seco · indisponível.
    "chuva"/"forte" só com 2+ fontes de acordo (ou 1 fonte só no ar e ≥2 mm)."""
    modelos, erros = {}, []
    q = urllib.parse.urlencode({
        "latitude": CHUVA_LAT, "longitude": CHUVA_LON, "hourly": "precipitation_probability,precipitation",
        "models": ",".join(CHUVA_MODELOS), "timezone": "America/Bahia",
        "start_date": hoje.isoformat(), "end_date": hoje.isoformat()})
    j, e = _get_json("https://api.open-meteo.com/v1/forecast?" + q, tentativas=(0, 15, 45, 90))
    if j and "hourly" in j:
        h = j["hourly"]
        hs = [int(t[11:13]) for t in h["time"]]
        for m, nome in CHUVA_MODELOS.items():
            if h.get(f"precipitation_{m}") is None:
                continue
            prob = {x: num(v) for x, v in zip(hs, h.get(f"precipitation_probability_{m}") or [])}
            mm = {x: num(v) for x, v in zip(hs, h[f"precipitation_{m}"])}
            modelos[nome] = _modelo(nome, prob, mm)
    else:
        erros.append(f"Open-Meteo: {e or 'sem dados'}")
    j, e = _get_json(f"https://api.met.no/weatherapi/locationforecast/2.0/complete?lat={CHUVA_LAT}&lon={CHUVA_LON}")
    if j:
        mm = {}
        for t in j.get("properties", {}).get("timeseries", []):
            quando = datetime.fromisoformat(t["time"].replace("Z", "+00:00")).astimezone(TZ)
            det = t.get("data", {}).get("next_1_hours", {}).get("details", {})
            if quando.date() == hoje and "precipitation_amount" in det:
                mm[quando.hour] = num(det["precipitation_amount"])
        if mm:
            modelos["Norueguês (MET)"] = _modelo("Norueguês (MET)", {}, mm)
    else:
        erros.append(f"MET: {e}")
    taf = taf_aeroporto(hoje)
    if taf is not None:
        modelos["Aeroporto (oficial)"] = taf
    agora = metar_aeroporto()
    if not modelos:
        return {"status": "indisponível", "extra": 0, "erro": "; ".join(erros), "modelos": {}, "horas": {},
                "agora": agora}

    sim = [v for v in modelos.values() if v["ve_chuva"]]
    mms = sorted(v["mm"] for v in modelos.values() if v["mm"] is not None) or [0.0]
    mediana = mms[len(mms) // 2]
    com_prob = [v["prob"] for v in modelos.values() if v["prob"]]
    prob_h = {x: sum(p.get(x, 0) for p in com_prob) / len(com_prob) for x in CHUVA_HORAS} if com_prob else {}
    quando = sorted({x for v in sim for x in v["horas"]})
    if len(sim) >= 2 or (len(modelos) == 1 and sim and sim[0]["mm"] >= CHUVA_MM_TOTAL):
        status = "forte" if mediana >= CHUVA_FORTE_MM or (len(modelos) == 1 and mediana >= CHUVA_FORTE_MM) else "chuva"
    elif sim or max(prob_h.values() or [0]) >= 40:
        status = "possível"
    else:
        status = "seco"
    extra = {"forte": EXTRA_CHUVA_FORTE, "chuva": EXTRA_CHUVA}.get(status, 0)
    return {"status": status, "extra": extra, "modelos": modelos, "horas": prob_h, "quando": quando,
            "mm": mediana, "concordam": len(sim), "total": len(modelos), "erro": "; ".join(erros),
            "agora": agora}


CHUVA_CODIGOS = ("RA", "SH", "TS", "DZ")          # chuva, pancada, trovoada, garoa (códigos de aviação)


def taf_aeroporto(hoje: date) -> dict | None:
    """Previsão oficial do aeroporto de Porto Seguro (TAF SBPS, feita por meteorologista). Vê chuva se algum
    trecho que cobre 17h–00h traz RA/SH/TS/DZ (PROB30 sozinho não conta)."""
    j, _ = _get_json("https://aviationweather.gov/api/data/taf?ids=SBPS&format=json", tentativas=(0, 10))
    if not j or not isinstance(j, list):
        return None
    ini = datetime(hoje.year, hoje.month, hoje.day, CHUVA_HORAS.start, tzinfo=TZ)
    fim = datetime(hoje.year, hoje.month, hoje.day, tzinfo=TZ) + timedelta(hours=CHUVA_HORAS.stop)
    validade = num(j[0].get("validTimeTo"))
    horas, textos = [], []
    for f in j[0].get("fcsts") or []:
        a = datetime.fromtimestamp(num(f.get("timeFrom")), TZ)
        b = datetime.fromtimestamp(num(f.get("timeTo")), TZ)
        wx = str(f.get("wxString") or "")
        if b <= ini or a >= fim or not any(c in wx for c in CHUVA_CODIGOS):
            continue
        if f.get("probability") and num(f.get("probability")) < 40:
            continue
        textos.append(wx)
        horas += [h for h in CHUVA_HORAS if a <= ini.replace(hour=h) < b]
    if validade and datetime.fromtimestamp(validade, TZ) < fim:
        cobre = f"cobre até {datetime.fromtimestamp(validade, TZ):%H}h"
    else:
        cobre = ""
    return {"ve_chuva": bool(horas), "mm": None, "prob_max": None, "horas": sorted(set(horas)), "prob": {},
            "texto": " ".join(textos), "cobre": cobre}


def metar_aeroporto() -> str:
    """Tempo agora no aeroporto de Porto Seguro (METAR SBPS): ex. '32°C, sem chuva' ou '24°C, chovendo'."""
    j, _ = _get_json("https://aviationweather.gov/api/data/metar?ids=SBPS&format=json", tentativas=(0, 10))
    if not j or not isinstance(j, list):
        return ""
    m = j[0]
    wx = str(m.get("wxString") or "")
    hora = datetime.fromisoformat(str(m.get("reportTime", "")).replace("Z", "+00:00")).astimezone(TZ) \
        if m.get("reportTime") else None
    if any(c in wx for c in ("TS",)):
        cond = "trovoada"
    elif "VC" in wx and any(c in wx for c in CHUVA_CODIGOS):
        cond = "pancada por perto"
    elif any(c in wx for c in CHUVA_CODIGOS):
        cond = "chovendo"
    else:
        cond = "sem chuva"
    return f"{num(m.get('temp')):.0f}°C, {cond}" + (f" (às {hora:%H:%M})" if hora else "")


def texto_chuva(c: dict) -> str:
    agora = f" · aeroporto agora: {c['agora']}" if c.get("agora") else ""
    return _texto_chuva(c) + agora


def _texto_chuva(c: dict) -> str:
    if c["status"] == "indisponível":
        return "previsão do tempo indisponível"
    faixa = (f" ({c['quando'][0]:02d}h–{(c['quando'][-1] + 1) % 24:02d}h)" if c.get("quando") else "")
    base = f"{c['concordam']} de {c['total']} modelos"
    return {"forte": f"🌧️ chuva forte prevista{faixa}, ~{f1(c['mm'])} mm · {base}",
            "chuva": f"🌧️ chuva prevista{faixa}, ~{f1(c['mm'])} mm · {base}",
            "possível": f"🌦️ chance de chuva{faixa} sem consenso ({base}) · fique de olho",
            "seco": "☀️ sem chuva prevista à noite"}[c["status"]]


def _texto(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "previsao-motoboys/1.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None


_WX_CHUVA = re.compile(r"^[-+]?(TS|SH|FZ)?(RA|DZ)+$|^[-+]?TSRA$")


def chuva_passada(datas: list[date]) -> dict[date, bool]:
    """Para cada dia do passado: choveu de 16h a 00h em Porto Seguro? Junta o que o aeroporto registrou
    (METAR SBPS, arquivo da Iowa State) com o histórico do Open-Meteo. Dia sem informação = não choveu
    (a previsão sai como antes). Só leitura, sem chave."""
    datas = sorted(set(datas))
    if not datas:
        return {}
    ini, fim = datas[0], datas[-1]
    leituras, mm = {}, {}
    f2 = fim + timedelta(days=1)
    csv_ = _texto("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=SBPS&data=metar"
                  f"&year1={ini.year}&month1={ini.month}&day1={ini.day}&year2={f2.year}&month2={f2.month}"
                  f"&day2={f2.day}&tz=America%2FBahia&format=onlycomma&latlon=no&report_type=3&report_type=4")
    for linha in (csv_ or "").splitlines()[1:]:
        p = linha.split(",", 2)
        if len(p) < 3 or len(p[1]) < 13:
            continue
        try:
            d, h = date.fromisoformat(p[1][:10]), int(p[1][11:13])
        except ValueError:
            continue
        if HORA_INI <= h < HORA_FIM and any(_WX_CHUVA.match(t) for t in p[2].split(" RMK")[0].split()[3:]):
            leituras[d] = leituras.get(d, 0) + 1
    for url in (f"https://archive-api.open-meteo.com/v1/archive?latitude={CHUVA_LAT}&longitude={CHUVA_LON}"
                f"&start_date={ini}&end_date={fim}&hourly=precipitation&timezone=America%2FBahia",
                f"https://api.open-meteo.com/v1/forecast?latitude={CHUVA_LAT}&longitude={CHUVA_LON}"
                "&hourly=precipitation&past_days=14&forecast_days=1&timezone=America%2FBahia"):
        try:
            j = json.loads(_texto(url) or "{}").get("hourly") or {}
        except ValueError:
            j = {}
        soma = {}
        for t, v in zip(j.get("time") or [], j.get("precipitation") or []):
            if v is not None and HORA_INI + 1 <= int(t[11:13]) < HORA_FIM:
                soma[t[:10]] = soma.get(t[:10], 0.0) + v
        for k, v in soma.items():
            mm.setdefault(date.fromisoformat(k), v)       # o arquivo vale; a previsão só completa os últimos dias
    out = {}
    for d in datas:
        n, m = leituras.get(d, 0), mm.get(d, 0.0)
        out[d] = n >= CHUVA_HIST_LEITURAS or (n >= 1 and m >= CHUVA_HIST_MM) or m >= CHUVA_HIST_MM_SO
    return out


def dias_base(hoje: date) -> list[tuple[str, date]]:
    out = [(f"-{i}sem", hoje - timedelta(weeks=i)) for i in range(1, 5)]
    m, a = (hoje.month - 1, hoje.year) if hoje.month > 1 else (12, hoje.year - 1)
    try:
        mes = date(a, m, hoje.day)
    except ValueError:                       # 31 → último dia do mês anterior
        mes = date(hoje.year, hoje.month, 1) - timedelta(days=1)
    if mes not in [d for _, d in out]:
        out.append(("mês", mes))
    return out


# ---------------------------------------------------------------- coleta
@dataclass
class Dia:
    dia: date
    piz_h: dict = field(default_factory=dict)     # hora -> pedidos delivery Pizzaria
    sushi_h: dict = field(default_factory=dict)   # hora -> entregas Sushi
    moto_h: dict = field(default_factory=dict)    # hora -> motoboys em turno
    motoboys: int = 0
    rua: float = 0.0
    vida: float = 0.0
    vida_n: int = 0
    atrasos: int = 0
    sushi_ok: bool = True
    fator: float = 1.0                           # feriado/véspera/promo daquele dia
    choveu: bool = False                         # choveu de 16h a 00h naquele dia (chuva_passada)

    @property
    def total_h(self) -> dict:
        return {h: self.piz_h.get(h, 0) + self.sushi_h.get(h, 0) for h in range(HORA_INI, HORA_FIM)}

    @property
    def pico(self) -> int:
        t = self.total_h
        return max(t, key=lambda h: (t[h], -h))

    @property
    def entregas_pico(self) -> int:
        return self.total_h[self.pico]

    @property
    def motos_pico(self) -> int:
        return self.moto_h.get(self.pico) or self.motoboys

    @property
    def eph(self) -> float:
        return self.entregas_pico / self.motos_pico if self.motos_pico else 0.0

    @property
    def pct_atraso(self) -> float:
        return self.atrasos / self.vida_n if self.vida_n else 0.0

    @property
    def estourou(self) -> bool:
        return self.pct_atraso > LIMITE_ATRASO_PCT or self.vida > LIMITE_VIDA_MEDIA


def eh_gerente(nome: str) -> bool:
    t = set(re.sub(r"[^a-z ]", "", str(nome).lower()).split())
    return any(g <= t for g in GERENTES)


def entregas_por_hora(api: Aliv, d: date) -> tuple[dict, dict]:
    """Pedidos delivery (não cancelados, não Pix pendente) criados de 16:00 a 23:59, por hora,
    e os motoboys (nome no audit) que levaram pedido criado em cada hora."""
    por_h, motos_h, page = {}, {}, 1
    while page < 50:
        lote = lista_pedidos(api.get("/admin/api/orders/audit", {
            "start_date": d.isoformat(), "end_date": d.isoformat(), "page": page, "limit": 200}))
        if not lote:
            break
        for o in lote:
            st = str(o.get("status") or "").upper()
            if str(o.get("delivery_type") or "").lower() != "delivery" or st.startswith("CANCEL") \
                    or st == "AGUARDANDO_PAGAMENTO":
                continue
            c = parse_dt(o.get("created_at"), d.year)
            if c and c.date() == d and HORA_INI <= c.hour < HORA_FIM:
                por_h[c.hour] = por_h.get(c.hour, 0) + 1
                m = str(o.get("driver") or "").strip()
                if m and m.lower() != "sem motoboy" and not eh_gerente(m):
                    motos_h.setdefault(c.hour, set()).add(m.lower())
        page += 1
    return por_h, motos_h


def janela_ops(api: Aliv, ini: datetime, fim: datetime) -> dict:
    f = "%Y-%m-%dT%H:%M:%S"
    r = api.get("/admin/api/operation-monitor/data",
                {"range_kind": "custom", "start": ini.strftime(f), "end": fim.strftime(f)}) or {}
    return (r.get("summary") or {}) if isinstance(r, dict) else {}


def conta_atrasos(api: Aliv, ini: datetime, fim: datetime, vida: dict | None = None) -> int:
    """Entregas (vida delivery) acima de 45 min na janela: divide a janela ao meio até
    isolar cada pedido. Num minuto com vários pedidos, estima pela média/mediana."""
    if vida is None:
        vida = janela_ops(api, ini, fim).get("life_delivery") or {}
    n, mx = int(num(vida.get("n"))), num(vida.get("max_min"))
    if n == 0 or mx <= LIMITE_MIN:
        return 0
    if num(vida.get("avg_min")) > LIMITE_MIN and num(vida.get("p50_min")) > LIMITE_MIN and n <= 2:
        return n
    if n == 1:
        return 1
    if fim - ini <= timedelta(minutes=1):
        if num(vida.get("avg_min")) > LIMITE_MIN:
            return n
        return max(1, math.ceil(n / 2)) if num(vida.get("p50_min")) > LIMITE_MIN else 1
    meio = ini + (fim - ini) / 2
    meio = meio.replace(second=0, microsecond=0)
    if meio <= ini:
        meio = ini + timedelta(minutes=1)
    return conta_atrasos(api, ini, meio) + conta_atrasos(api, meio, fim)


def motoboys_do_dia(api: Aliv, d: date) -> int:
    """Motoboys que trabalharam no dia (drivers-report): 3+ entregas, gerentes fora."""
    rel = api.get("/admin/api/finance/drivers-report", {
        "start": d.isoformat(), "end": (d + timedelta(days=1)).isoformat(),
        "tipo": "entrega,financeiro", "date_basis": "delivery"})
    rows = (rel.get("rows") if isinstance(rel, dict) else []) or []
    return sum(1 for r in rows if int(num(r.get("entregas"))) >= MIN_ENTREGAS and not eh_gerente(r.get("name", "")))


def coletar_dia(api: Aliv, api_sushi: Aliv | None, d: date) -> Dia:
    x = Dia(d)
    x.piz_h, motos = entregas_por_hora(api, d)
    if api_sushi is not None:
        try:
            x.sushi_h, ms = entregas_por_hora(api_sushi, d)
            for h, v in ms.items():
                motos.setdefault(h, set()).update(v)
        except (AlivError, OSError) as e:
            print(f"aviso: Sushi {d} falhou: {e}", file=sys.stderr)
            x.sushi_ok = False
    else:
        x.sushi_ok = False
    x.moto_h = {h: len(v) for h, v in motos.items()}
    x.motoboys = motoboys_do_dia(api, d)
    x.fator = contexto(d, False)[0]
    ini = datetime(d.year, d.month, d.day, HORA_INI, tzinfo=TZ)
    fim = datetime(d.year, d.month, d.day, tzinfo=TZ) + timedelta(hours=HORA_FIM)
    s = janela_ops(api, ini, fim)
    vida, rua = s.get("life_delivery") or {}, s.get("street") or {}
    x.vida, x.vida_n, x.rua = num(vida.get("avg_min")), int(num(vida.get("n"))), num(rua.get("avg_min"))
    x.atrasos = conta_atrasos(api, ini, fim, vida)
    return x


def atraso_semana(api: Aliv, hoje: date) -> list[tuple[date, int, int, float]]:
    """Dias dos últimos 7 com entrega acima de 45 min: (dia, atrasos, n, vida média)."""
    def um(d: date):
        ini = datetime(d.year, d.month, d.day, HORA_INI, tzinfo=TZ)
        fim = datetime(d.year, d.month, d.day, tzinfo=TZ) + timedelta(hours=HORA_FIM)
        vida = janela_ops(api, ini, fim).get("life_delivery") or {}
        return d, conta_atrasos(api, ini, fim, vida), int(num(vida.get("n"))), num(vida.get("avg_min"))
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(um, [hoje - timedelta(days=i) for i in range(7, 0, -1)]))
    return [r for r in res if r[1] > 0]


# ---------------------------------------------------------------- previsão
RUA_MAX_VALIDA = 60                  # rua média acima disso = dado quebrado no ALIV (pedidos não finalizados)
MES_FORA = 1.5                       # dia do mês passado fora de 1/1,5 a 1,5× a média das semanas = fora do padrão


def descartar_mes(base: list[tuple[str, Dia]]) -> set:
    """O dia do mês passado só entra se parecer com as 4 semanas. Em 10/11/2026 ele caiu num sábado com
    915 entregas e rua de 213 min (dado quebrado) e levou a previsão de 9–10 para 13–14."""
    sem = [x.entregas_pico / x.fator for k, x in base if k != "mês" and x.entregas_pico > 0]
    out = set()
    for k, x in base:
        if k != "mês":
            continue
        media = sum(sem) / len(sem) if sem else 0
        r = (x.entregas_pico / x.fator) / media if media else 1
        if x.rua > RUA_MAX_VALIDA or x.vida > 3 * RUA_MAX_VALIDA or not (1 / MES_FORA <= r <= MES_FORA):
            out.add(k)
    return out


def descartar_chuva(base: list[tuple[str, Dia]]) -> set:
    """Dia de comparação em que choveu não entra na conta (nem no movimento previsto, nem no ritmo dos
    motoboys), desde que sobrem pelo menos 2 semanas secas com movimento. Sábado 05/12/2026 choveu e fez
    +23% no pico e +37% no dia; na conta, levaria o sábado 12/12 de ~92 para ~100 entregas no pico."""
    secos = [k for k, x in base if k != "mês" and not x.choveu and x.entregas_pico > 0]
    if len(secos) < CHUVA_HIST_MIN_SECOS:
        return set()
    return {k for k, x in base if x.choveu}


def recomendar(base: list[tuple[str, Dia]], fator: float) -> dict:
    pesos = {f"-{i + 1}sem": p for i, p in enumerate(PESOS)} | {"mês": PESO_MES}
    choveu = descartar_chuva(base)
    base = [(k, x) for k, x in base if k not in choveu]
    usados = [(pesos[k], x) for k, x in base if x.entregas_pico > 0 and k not in descartar_mes(base)]
    tot = sum(p for p, _ in usados) or 1.0
    pico_prev = sum(p * x.entregas_pico / x.fator for p, x in usados) / tot * fator
    dia_prev = sum(p * sum(x.total_h.values()) / x.fator for p, x in usados) / tot * fator
    horas_prev = {h: sum(p * x.total_h[h] / x.fator for p, x in usados) / tot * fator
                  for h in range(HORA_INI, HORA_FIM)}

    fora = descartar_mes(base)
    bons = [x for k, x in base if k not in fora and not x.estourou and x.eph > 0
            and x.entregas_pico >= pico_prev * MOVIMENTO_MIN]
    ruins = [x for k, x in base if k not in fora and x.estourou and x.eph > 0]
    # Um dia no tempo prova que o motoboy aguenta PELO MENOS aquele ritmo (dia fraco tem ritmo baixo por falta
    # de pedido, não de fôlego). Por isso vale o maior entre o ritmo que já funcionou (6,0) e o desses dias.
    cap = max([CAPACIDADE_PADRAO] + [x.eph for x in bons])
    cap_hist = max(cap, CAPACIDADE_MIN)
    # Regra das 2 entregas por saída: ciclo = ida e volta (2 × tempo médio de rua) + espera na loja.
    ruas = [(pesos[k], x.rua) for k, x in base if x.rua > 0]
    rua = sum(p * r for p, r in ruas) / sum(p for p, _ in ruas) if ruas else RUA_PADRAO
    ciclo = 2 * rua + ESPERA_LOJA
    cap_saida = MAX_POR_SAIDA * 60 / ciclo if MAX_POR_SAIDA else float("inf")
    cap = min(cap_hist, cap_saida)
    if pico_prev <= 0:
        return {"pico_prev": 0.0, "dia_prev": 0.0, "cap": cap, "lo": 1, "hi": 2, "base_cap": None,
                "ruins": ruins, "horas_prev": horas_prev, "cap_hist": cap_hist, "rua": rua, "ciclo": ciclo,
                "por_saida": cap_saida < cap_hist, "choveu": choveu}
    alvo = pico_prev / cap
    lo = max(1, math.floor(alvo))
    hi = max(lo + 1, math.ceil(alvo)) if alvo - lo > 0.15 or alvo == lo else lo + 1
    # piso: um dia que estourou com pico parecido (±10%) pede mais motoboys do que ele tinha
    # (só conta se o ritmo passou da capacidade: se cada motoboy fez pouco e mesmo assim atrasou,
    # o gargalo foi a cozinha/expedição, e mais motoboy não resolve)
    piso = max([x.motos_pico + 1 for x in ruins
                if 0.9 <= x.entregas_pico / pico_prev <= 1.1 and x.eph > cap] or [0])
    if piso > lo:
        lo, hi = piso, max(hi, piso + 1)
    if hi - lo > 1:
        lo = hi - 1
    return {"pico_prev": pico_prev, "dia_prev": dia_prev, "cap": cap, "lo": lo, "hi": hi,
            "base_cap": next((x for x in bons if x.eph > CAPACIDADE_PADRAO and x.eph == cap), None), "ruins": ruins,
            "horas_prev": horas_prev, "cap_hist": cap_hist, "rua": rua, "ciclo": ciclo,
            "por_saida": cap_saida < cap_hist, "choveu": choveu}


# ---------------------------------------------------------------- texto
def f1(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def linha_hist(k: str, x: Dia) -> str:
    sushi = "" if x.sushi_ok else " (sem Sushi)"
    marca = " ⚠️ estourou" if x.estourou else " ✅"
    return (f"{x.dia:%d/%m} {DIAS_CURTO[x.dia.weekday()]}: {sum(x.total_h.values())} entregas{sushi} · "
            f"{x.motoboys} motoboys · pico {x.pico}h {x.entregas_pico} ({f1(x.eph)}/moto/h) · "
            f"rua {x.rua:.0f} · vida {x.vida:.0f} min · {x.atrasos} >45min ({x.pct_atraso * 100:.0f}%){marca}")


def mensagem(hoje: date, base: list[tuple[str, Dia]], rec: dict, motivos: list[str],
             semana: list[tuple[date, int, int, float]]) -> str:
    L = [f"*Tili — Motoboys hoje {hoje:%d/%m} ({DIAS[hoje.weekday()]})*",
         f"👉 Chamar *{rec['lo']} a {rec['hi']} motoboys*"]
    b = rec["base_cap"]
    porque1 = (f"Pico previsto ~{rec['pico_prev']:.0f} entregas/h (Pizzaria + Sushi)"
               + (f", {', '.join(motivos)}" if motivos else "") + ".")
    if rec.get("por_saida"):
        porque2 = (f"Até {MAX_POR_SAIDA} entregas por saída: ida e volta ~{rec['ciclo']:.0f} min "
                   f"(rua {rec['rua']:.0f} × 2 + {ESPERA_LOJA}) → ~{f1(rec['cap'])} entregas/motoboy/h "
                   f"(hoje fazem {f1(max(x.eph for _, x in base))} saindo com mais pedidos).")
    elif b:
        porque2 = (f"Sem atraso, cada motoboy faz até {f1(rec['cap'])} entregas/h no pico "
                   f"(como em {b.dia:%d/%m}, com {b.motos_pico} em turno).")
    else:
        porque2 = f"Ritmo seguro: {f1(rec['cap'])} entregas/motoboy/h no pico (o que já funcionou sem atraso)."
    c = rec.get("chuva")
    L += [porque1, porque2]
    if c:
        L.append(texto_chuva(c))
        if c["status"] in ("chuva", "forte"):
            L.append(f"🌧️ *Com chuva: chame +{EXTRA_CHUVA} a {EXTRA_CHUVA_FORTE} motoboys "
                     f"({rec['lo'] + EXTRA_CHUVA} a {rec['hi'] + EXTRA_CHUVA_FORTE})*")
        elif c["status"] == "possível":
            L.append(f"Se chover: +{EXTRA_CHUVA} a {EXTRA_CHUVA_FORTE} motoboys "
                     f"({rec['lo'] + EXTRA_CHUVA} a {rec['hi'] + EXTRA_CHUVA_FORTE})")
    L += ["", "*Últimas 4 semanas*"]
    fora_chuva = rec.get("choveu") or set()
    L += [linha_hist(k, x) + (" — 🌧️ choveu, não entrou na conta" if k in fora_chuva
                              else " — 🌧️ choveu" if x.choveu else "")
          for k, x in base if k != "mês"]
    mes = [x for k, x in base if k == "mês"]
    if mes:
        L.append("Mês passado: " + linha_hist("mês", mes[0])
                 + (" — 🌧️ choveu, não entrou na conta" if "mês" in fora_chuva
                    else " — fora do padrão, não entrou na conta" if "mês" in descartar_mes(base) else ""))
    if semana is None:
        L += ["", "Atraso da semana passada: indisponível (o ALIV não respondeu)."]
    elif semana:
        L += ["", f"⚠️ *Atraso na semana passada* ({len(semana)} de 7 dias, entregas >45min): " + " · ".join(
            f"{DIAS_CURTO[d.weekday()]} {d:%d/%m} {a}" for d, a, n, v in semana)]
    else:
        L += ["", "✅ Semana passada sem entrega acima de 45 min."]
    return "\n".join(L)


# ---------------------------------------------------------------- cache de teste
def gravar_dados(arq: Path, base: list, semana: list) -> None:
    def dia(x: Dia) -> dict:
        d = asdict(x)
        d["dia"] = x.dia.isoformat()
        return d
    arq.write_text(json.dumps({"base": [[k, dia(x)] for k, x in base],
                               "semana": [[d.isoformat(), a, n, v] for d, a, n, v in (semana or [])]}),
                   encoding="utf-8")


def ler_dados(arq: Path) -> tuple[list, list]:
    j = json.loads(arq.read_text(encoding="utf-8"))
    base = []
    for k, d in j["base"]:
        d["dia"] = date.fromisoformat(d["dia"])
        for c in ("piz_h", "sushi_h", "moto_h"):
            d[c] = {int(h): v for h, v in d[c].items()}
        base.append((k, Dia(**d)))
    return base, [(date.fromisoformat(d), a, n, v) for d, a, n, v in j["semana"]]


# ---------------------------------------------------------------- main
def fone_remetente(var: str) -> str:
    """Sem WHATSAPP_JOSUE / WHATSAPP_CAMILO, usa o número do mesmo nome em DESPESAS_REMETENTES
    ("numero=Nome,numero=Nome", a lista das despesas)."""
    chave = var.removeprefix("WHATSAPP_").lower()
    for item in os.environ.get("DESPESAS_REMETENTES", "").split(","):
        num_, _, nome = item.partition("=")
        nome = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
        if chave in nome.split():
            return re.sub(r"\D", "", num_)
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="Previsão de motoboys do dia (ALIV, só leitura)")
    ap.add_argument("--data", help="dia da previsão (AAAA-MM-DD); padrão: hoje")
    ap.add_argument("--promo", action="store_true", help="considera promoção hoje")
    ap.add_argument("--correcao", metavar="MOTIVO",
                    help="reenvio corrigido: a legenda sai como '⚠️ CORREÇÃO … desconsidere o anterior' (regra do Emerson, 09/11/2026)")
    ap.add_argument("--whatsapp", action="store_true",
                    help="envia para WHATSAPP_EMERSON, WHATSAPP_JOSUE e WHATSAPP_CAMILO")
    ap.add_argument("--raw", metavar="PASTA", help="salva as respostas cruas do ALIV (diagnóstico, não commitar)")
    ap.add_argument("--painel", metavar="ARQ.png", help="salva o painel largo (3 colunas) em PNG neste arquivo")
    ap.add_argument("--painel-celular", metavar="ARQ.png", help="salva o painel vertical (iPhone) em PNG neste arquivo")
    ap.add_argument("--painel-ipad", metavar="ARQ.png", help="salva o painel do iPad (2360 × 1640) em PNG neste arquivo")
    ap.add_argument("--sem-painel", action="store_true", help="não gera o painel (manda só o texto)")
    ap.add_argument("--salvar-dados", metavar="ARQ.json", help="guarda os números coletados (para testar o painel)")
    ap.add_argument("--usar-dados", metavar="ARQ.json", help="usa números já coletados, sem consultar o ALIV")
    args = ap.parse_args()

    user, pwd = os.environ.get("ALIV_USER"), os.environ.get("ALIV_PASS")
    if not user or not pwd:
        print("ERRO: defina ALIV_USER e ALIV_PASS nas variáveis de ambiente.", file=sys.stderr)
        return 2
    hoje = date.fromisoformat(args.data) if args.data else datetime.now(TZ).date()
    raw = Path(args.raw) if args.raw else None
    api = AlivResiliente(user, pwd, raw_dir=raw)
    api_sushi = None
    us, ps = os.environ.get("ALIV_USER_SUSHI"), os.environ.get("ALIV_PASS_SUSHI")
    if us and ps:
        api_sushi = AlivResiliente(us, ps, raw_dir=raw / "sushi" if raw else None)
        try:
            api_sushi.login()
        except (AlivError, OSError) as e:
            print(f"aviso: login do Sushi falhou: {e}", file=sys.stderr)
            api_sushi = None

    try:
        api.login()
        if args.usar_dados:
            base, semana = ler_dados(Path(args.usar_dados))
        else:
            dias = dias_base(hoje)
            with ThreadPoolExecutor(3) as ex:
                base = list(zip([k for k, _ in dias], ex.map(lambda kd: coletar_dia(api, api_sushi, kd[1]), dias)))
            try:
                semana = atraso_semana(api, hoje)
            except (AlivError, OSError) as e:      # o alerta é extra: sem ele o painel sai do mesmo jeito
                print(f"aviso: atraso da semana passada indisponível: {e}", file=sys.stderr)
                semana = None
            if args.salvar_dados:
                gravar_dados(Path(args.salvar_dados), base, semana)
    except AlivError as e:
        print(f"Tili — Motoboys {hoje:%d/%m} — ERRO no ALIV\n\n{e}")
        return 1

    try:
        passado = chuva_passada([x.dia for _, x in base])
    except Exception as e:              # a chuva do passado é extra: sem ela a previsão sai como antes
        print(f"aviso: chuva dos dias de comparação indisponível: {e}", file=sys.stderr)
        passado = {}
    for _, x in base:
        x.choveu = bool(passado.get(x.dia))
    fator, motivos = contexto(hoje, args.promo)
    rec = recomendar(base, fator)
    chuva = previsao_chuva(hoje)
    rec["chuva"] = chuva
    # Emerson (08/11/2026): a recomendação principal fica normal; a chuva aparece à parte,
    # com "+2 a 3 motoboys" quando os modelos concordam (ou "se chover" quando há só chance).
    texto = mensagem(hoje, base, rec, motivos, semana)
    print(texto)

    print("\n--- detalhe por hora (entregas Pizzaria+Sushi / motoboys em turno) ---", file=sys.stderr)
    for k, x in base:
        t = x.total_h
        print(f"{k:>5} {x.dia:%d/%m}: " + " ".join(f"{h}h {t[h]}/{x.moto_h.get(h, 0)}" for h in t), file=sys.stderr)
    print(f"capacidade {rec['cap']:.2f}/moto/h · pico previsto {rec['pico_prev']:.1f} · "
          f"dia previsto {rec['dia_prev']:.0f} · fator {fator:.2f}", file=sys.stderr)

    # Emerson (08/11/2026): painel vertical (iPhone) para Josué e Camilo; para ele, iPad (2360 × 1640) e iPhone.
    paineis: dict = {}
    if not args.sem_painel and (args.painel or args.painel_celular or args.painel_ipad or args.whatsapp):
        tmp = Path(tempfile.mkdtemp())
        destinos = {"celular": Path(args.painel_celular) if args.painel_celular else tmp / f"motoboys_{hoje:%d-%m}_celular.png",
                    "ipad": Path(args.painel_ipad) if args.painel_ipad else tmp / f"motoboys_{hoje:%d-%m}_ipad.png"}
        if args.painel:
            destinos["largo"] = Path(args.painel)
        from painel_motoboys import gerar_painel
        for tipo, destino in destinos.items():
            try:
                paineis[tipo] = gerar_painel(destino, hoje, base, rec, motivos, semana,
                                             celular=tipo == "celular", ipad=tipo == "ipad")
                print(f"PAINEL {tipo}: {paineis[tipo]}", file=sys.stderr)
            except Exception as e:      # o painel nunca derruba a previsão em texto
                print(f"PAINEL {tipo}: não gerado — {e}", file=sys.stderr)

    if not args.whatsapp:
        print("\nWHATSAPP: não enviado (sem --whatsapp).", file=sys.stderr)
        return 0
    # Como o painel de vendas: vai só a imagem (legenda curta); o texto só se nenhuma imagem sair.
    legenda = f"Motoboys hoje {hoje:%d/%m}: chamar {rec['lo']} a {rec['hi']}"
    if chuva["status"] in ("chuva", "forte"):
        legenda += f" · com chuva +{EXTRA_CHUVA} a {EXTRA_CHUVA_FORTE}"
    if args.correcao:
        legenda = f"⚠️ CORREÇÃO — {legenda}. O painel anterior estava errado ({args.correcao}), desconsidere."
        texto = f"⚠️ CORREÇÃO ({args.correcao}) — desconsidere a mensagem anterior.\n\n" + texto
    enviados = 0
    for var in DESTINOS:
        fone = re.sub(r"\D", "", os.environ.get(var, "")) or fone_remetente(var)
        if not fone:
            print(f"WHATSAPP: {var} não definida — pulado.", file=sys.stderr)
            continue
        tipos = ["ipad", "celular"] if var == "WHATSAPP_EMERSON" else ["celular"]   # Emerson: iPad e iPhone
        foi = False
        for tipo in tipos:
            arq = paineis.get(tipo) or paineis.get("ipad" if tipo == "celular" else "celular")
            if arq is None:
                continue
            try:
                api.enviar_whatsapp(fone, legenda if tipo != "celular" or len(tipos) == 1
                                    else f"Versão iPhone — {hoje:%d/%m}", arquivo=arq)
                foi = True
                print(f"WHATSAPP: painel {tipo} enviado para {var}.", file=sys.stderr)
            except (AlivError, OSError) as e:
                print(f"WHATSAPP: painel {tipo} não enviado para {var} — {e}", file=sys.stderr)
        if not foi:
            try:
                api.enviar_whatsapp(fone, texto)
                foi = True
                print(f"WHATSAPP: texto enviado para {var} (sem painel).", file=sys.stderr)
            except (AlivError, OSError) as e:
                print(f"WHATSAPP: {var} falhou — {e}", file=sys.stderr)
        enviados += foi
    return 0 if enviados else 3


if __name__ == "__main__":
    sys.exit(main())
