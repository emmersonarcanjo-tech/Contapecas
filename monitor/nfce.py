#!/usr/bin/env python3
"""NFC-e da Tili Pizzaria (loja 150) e da Tili Sushi (loja 155) — lista do dia e emissão sob comando.

Dois subcomandos:

  listar  Lê os pedidos criados no dia, separa em EMITIR / NÃO EMITIR / ATENÇÃO
          pelas regras de cada loja, grava um arquivo por loja
          (monitor/nfce/AAAA-MM-DD.json = Pizzaria, monitor/nfce/sushi/AAAA-MM-DD.json
          = Sushi) e manda uma lista por loja pro WhatsApp do Emerson. NÃO emite
          nada. É o que as Rotinas rodam. --loja escolhe uma só (padrão: as duas).

  emitir  Emite as NFC-e da lista aprovada do dia de UMA loja (--data e --loja
          obrigatórios). Só roda quando o Emerson manda "emite" numa sessão. Uma
          nota por vez, no máximo 200. Com --dry-run não faz nenhum POST.

Logins: Pizzaria com ALIV_USER / ALIV_PASS, Sushi com ALIV_USER_SUSHI / ALIV_PASS_SUSHI
(mesmo cliente e envio por WhatsApp do monitor.py).
Nunca grava CNPJ, chave de acesso, token, CSC ou senha em arquivo, log ou commit:
a conferência de CNPJ (posições 7 a 20 da chave) é feita só em memória, contra
/admin/api/stores/{loja}/fiscal-profiles e fiscal-config lidos na hora.

Uso:
  python3 monitor/nfce.py listar                         # hoje, as duas lojas (antes das 04:00 vale ontem)
  python3 monitor/nfce.py listar --data 2026-11-08 --loja sushi --dry-run
  python3 monitor/nfce.py emitir --data 2026-11-08 --loja sushi --dry-run
  python3 monitor/nfce.py emitir --data 2026-11-08 --loja pizzaria   # emite de verdade

Códigos de saída (com as duas lojas, vale o mais grave: 1 > 2 > 3):
  0 ok (ou dry-run)
  1 erro de login/ALIV
  2 faltam as variáveis de login da loja pedida
  3 tudo feito, mas o WhatsApp não aceitou a mensagem (a Rotina só registra a falha; nada vai por e-mail)
  4 emissão interrompida por LIMIT_REACHED (pacote de notas esgotado)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import BASE_URL, TZ, Aliv, AlivError, brl, lista_pedidos, num, parse_dt  # noqa: E402

PASTA = Path(__file__).resolve().parent / "nfce"
PIZZARIA, SUSHI = 150, 155
LOJAS = {
    PIZZARIA: {"nome": "Tili Pizzaria", "slug": "pizzaria", "env": ("ALIV_USER", "ALIV_PASS"),
               "pasta": PASTA, "assunto": "NFC-e Tili", "status": {"CONCLUIDO", "ENTREGUE"}},
    SUSHI: {"nome": "Tili Sushi", "slug": "sushi", "env": ("ALIV_USER_SUSHI", "ALIV_PASS_SUSHI"),
            "pasta": PASTA / "sushi", "assunto": "NFC-e Tili Sushi", "status": {"CONCLUIDO"}},
}
MAX_POR_EXECUCAO = 200
VIRADA_H = 4                 # antes das 04:00, "hoje" ainda é o dia anterior

FISCAL_PENDENTE = {"", "PENDENTE"}

# iFood: merchant → (nome, emite pagamento online iFood?)
IFOOD_PIZZARIA = "21f5f70c-dd67-4f86-b6b5-961ac09161ff"
IFOOD_BURGUER = "34e58883-b578-4dde-812f-95ca1a14d373"
IFOOD_PIZZARIA_20 = "c1577426-a0fd-420f-ad1e-cfbade3d7740"
MERCHANTS = {
    IFOOD_PIZZARIA: ("iFood Tili Pizzaria", False),
    IFOOD_BURGUER: ("iFood Tili Burguer", True),
    IFOOD_PIZZARIA_20: ("iFood Tili Pizzaria 2.0", True),
}
ORDEM_LOJAS = ["Loja (app próprio)", "Loja (PDV/balcão)", "iFood Tili Pizzaria",
               "iFood Tili Burguer", "iFood Tili Pizzaria 2.0",
               "Sushi (app próprio)", "Sushi (PDV/balcão)", "iFood Tili Sushi"]

RE_REJ_TROCO = re.compile(r"aus[eê]ncia de troco", re.I)


# ---------------------------------------------------------------- utilidades
def sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower()


def dm(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def hoje_operacional(agora: datetime) -> date:
    return agora.date() - timedelta(days=1) if agora.hour < VIRADA_H else agora.date()


def dig(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


# ---------------------------------------------------------------- pagamento
def partes_pagamento(texto: str) -> list[tuple[str, float | None]]:
    """'Dinheiro (Troco -> R$ 1.01): 3.99 (Troco: 0.00) | Pix: 25.00' → [(nome, valor), ...]."""
    out = []
    for parte in str(texto or "").split("|"):
        parte = parte.strip()
        if not parte:
            continue
        m = re.match(r"^(.*?):\s*(-?\d+(?:\.\d+)?)\s*(?:\(Troco:[^)]*\))?\s*$", parte)
        out.append((m.group(1).strip(), float(m.group(2))) if m else (parte, None))
    return out


def tipo_pagamento(nome: str) -> str:
    """dinheiro | pix | pix_online | pix_online_pendente | credito | debito | vale |
    ifood_online | bloqueado (fiado/carteira/conta func.) | aberto | desconhecido"""
    n = sem_acento(nome)
    if n.startswith("ifood online") or n == "ifood":
        return "ifood_online"
    if "fiado" in n or "carteira" in n or "conta func" in n or "saldo" in n:
        return "bloqueado"
    if "dinheiro" in n:
        return "dinheiro"
    if "pix online" in n:
        return "pix_online" if "pago" in n else "pix_online_pendente"
    if "pix" in n:
        return "pix"
    if "credito" in n:
        return "credito"
    if "debito" in n:
        return "debito"
    if re.search(r"alelo|ticket|\bvr\b|pluxee|sodexo|refeicao|alimentacao|\bvale\b|ben visa|caju|flash|swile", n):
        return "vale"
    if "em aberto" in n or n in ("", "-", "pendente"):
        return "aberto"
    return "desconhecido"


PERMITIDO_LOJA = {"pix", "pix_online", "credito", "debito", "vale"}
PERMITIDO_MAQUININHA = {"pix", "credito", "debito", "vale"}


def loja_do_pedido(det: dict, loja: int = PIZZARIA) -> tuple[str, str | None]:
    """(rótulo da origem, merchant iFood ou None)."""
    canal = str(det.get("platform_slug") or "").lower()
    meta = det.get("payment_metadata") if isinstance(det.get("payment_metadata"), dict) else {}
    merchant = meta.get("ifood_merchant_id")
    if loja == SUSHI:
        if canal == "ifood" or merchant:
            return "iFood Tili Sushi", merchant
        return ("Sushi (app próprio)" if canal == "app" else "Sushi (PDV/balcão)"), None
    if canal == "ifood" or merchant:
        nome = MERCHANTS.get(merchant, (f"iFood ? ({det.get('branch_label') or 'loja desconhecida'})", None))[0]
        return nome, merchant
    return ("Loja (app próprio)" if canal == "app" else "Loja (PDV/balcão)"), None


def classificar(det: dict, loja_id: int = PIZZARIA) -> tuple[str, str]:
    """('EMITIR' | 'NAO_EMITIR' | 'ATENCAO', regra/motivo)."""
    loja, merchant = loja_do_pedido(det, loja_id)
    partes = partes_pagamento(det.get("payment_method") or det.get("payment") or "")
    tipos = [tipo_pagamento(n) for n, _ in partes] or ["aberto"]
    if num(det.get("balance_used")) > 0:
        tipos.append("bloqueado")

    if "bloqueado" in tipos:
        return "ATENCAO", "fiado / carteira / conta func. — decidir manualmente"
    if "aberto" in tipos:
        return "ATENCAO", "pagamento em aberto"
    if "pix_online_pendente" in tipos:
        return "ATENCAO", "Pix Online não confirmado como pago"
    if "desconhecido" in tipos:
        return "ATENCAO", "forma de pagamento não reconhecida"

    if loja_id == SUSHI:                    # Sushi: tudo menos dinheiro, inclusive online e iFood online
        permitidos = PERMITIDO_LOJA | {"ifood_online"}
    elif merchant is None and loja.startswith("iFood"):
        return "ATENCAO", "pedido iFood sem merchant conhecido"
    elif merchant is None:
        permitidos = PERMITIDO_LOJA
    elif MERCHANTS[merchant][1]:            # Burguer e 2.0: tudo menos dinheiro
        permitidos = PERMITIDO_MAQUININHA | {"ifood_online"}
    else:                                   # iFood Tili Pizzaria: só maquininha do motoboy
        permitidos = PERMITIDO_MAQUININHA
        if "ifood_online" in tipos and any(t in permitidos for t in tipos):
            return "ATENCAO", "iFood Tili Pizzaria misto online + maquininha"

    if any(t in permitidos for t in tipos):
        return "EMITIR", "misto com dinheiro" if "dinheiro" in tipos else "ok"
    if set(tipos) == {"dinheiro"}:
        return "NAO_EMITIR", "dinheiro"
    if "ifood_online" in tipos:
        return "NAO_EMITIR", "pagamento online iFood (Tili Pizzaria)"
    return "NAO_EMITIR", "forma não permitida: " + ", ".join(sorted(set(tipos)))


# ---------------------------------------------------------------- coleta
def coletar(api: Aliv, dia: date, loja_id: int = PIZZARIA) -> dict:
    """Pedidos criados em `dia` na loja `loja_id`, com detalhe e classificação."""
    brutos: dict = {}
    page = 1
    while page < 200:
        lote = lista_pedidos(api.get("/admin/api/orders/audit",
                                     {"start_date": dia.isoformat(), "end_date": dia.isoformat(), "page": page}))
        if not lote:
            break
        for o in lote:
            if isinstance(o, dict) and o.get("id") is not None:
                brutos.setdefault(o["id"], o)
        page += 1   # has_more do ALIV não é confiável

    def detalhe(i):
        d = api.get(f"/admin/api/orders/{i}")
        return d["order"] if isinstance(d, dict) and isinstance(d.get("order"), dict) else d

    with ThreadPoolExecutor(max_workers=6) as ex:
        dets = dict(zip(brutos, ex.map(detalhe, brutos)))

    pedidos, contagem = [], {"cancelados": 0, "abertos": 0, "ja_emitidos": 0, "outra_loja": 0, "outro_dia": 0}
    for oid, item in brutos.items():
        det = {**item, **(dets[oid] if isinstance(dets[oid], dict) else {})}
        if item.get("store_id") not in (None, loja_id):
            contagem["outra_loja"] += 1
            continue
        criado = parse_dt(item.get("created_at") or det.get("created_at_fmt"), dia.year)
        if criado is None or criado.date() != dia:
            contagem["outro_dia"] += 1
            continue
        st = str(det.get("status") or "").strip().upper()
        if st.startswith("CANCELADO"):
            contagem["cancelados"] += 1
            continue
        if st not in LOJAS[loja_id]["status"]:
            contagem["abertos"] += 1
            continue
        fiscal = str(det.get("fiscal_status") or "").strip().upper()
        if fiscal == "AUTORIZADO":
            contagem["ja_emitidos"] += 1
            continue
        loja, merchant = loja_do_pedido(det, loja_id)
        if fiscal not in FISCAL_PENDENTE:
            grupo, regra = "ATENCAO", f"fiscal_status {fiscal}"
        else:
            grupo, regra = classificar(det, loja_id)
        pedidos.append({
            "id": oid,
            "codigo": det.get("wabiz_id") or str(oid),
            "hora": criado.strftime("%H:%M"),
            "valor": round(num(det.get("total_value", item.get("total"))), 2),
            "pagamento": str(det.get("payment_method") or item.get("payment") or ""),
            "loja": loja,
            "merchant": merchant,
            "canal": str(det.get("platform_slug") or "").lower(),
            "delivery": str(det.get("delivery_type") or "").lower() == "delivery",
            "grupo": grupo,
            "regra": regra,
        })
    pedidos.sort(key=lambda p: (p["hora"], p["id"]))
    return {"pedidos": pedidos, "contagem": contagem}


# ---------------------------------------------------------------- texto da lista
def _soma(ps) -> float:
    return round(sum(p["valor"] for p in ps), 2)


def texto_lista(dia: date, col: dict, loja_id: int = PIZZARIA) -> tuple[str, str]:
    """(assunto, corpo)."""
    ps = col["pedidos"]
    emitir = [p for p in ps if p["grupo"] == "EMITIR"]
    nao = [p for p in ps if p["grupo"] == "NAO_EMITIR"]
    aten = [p for p in ps if p["grupo"] == "ATENCAO"]
    assunto = f"{LOJAS[loja_id]['assunto']} — {dm(dia)} — {len(emitir)} a emitir / {brl(_soma(emitir))}"
    L = [f"*{assunto}*", "", f"*EMITIR — {len(emitir)} / {brl(_soma(emitir))}*"]
    lojas = sorted({p["loja"] for p in emitir}, key=lambda x: (ORDEM_LOJAS.index(x) if x in ORDEM_LOJAS else 99, x))
    for loja in lojas:
        g = [p for p in emitir if p["loja"] == loja]
        L.append(f"• {loja}: {len(g)} / {brl(_soma(g))}")
    if not emitir:
        L.append("• nenhum pedido")
    L += ["", f"*NÃO EMITIR — {len(nao)} / {brl(_soma(nao))}*"]
    for regra in sorted({p["regra"] for p in nao}):
        g = [p for p in nao if p["regra"] == regra]
        L.append(f"• {regra}: {len(g)} / {brl(_soma(g))}")
    if not nao:
        L.append("• nenhum pedido")
    L += ["", f"*ATENÇÃO — {len(aten)}*"]
    for p in aten:
        L.append(f"• #{p['codigo']} {p['hora']} {brl(p['valor'])} — {p['pagamento']} — {p['regra']}")
    if not aten:
        L.append("• nada")
    c = col["contagem"]
    L += ["", f"Fora da lista: {c['cancelados']} cancelados, {c['abertos']} ainda abertos, "
              f"{c['ja_emitidos']} já com nota.", "",
          f"Responda *emite {LOJAS[loja_id]['slug']}* para emitir (ou *emite* para as duas lojas)."]
    return assunto, "\n".join(L)


def detalhe_texto(col: dict) -> str:
    L = []
    for p in col["pedidos"]:
        L.append(f"{p['grupo']:<10} #{p['codigo']:<10} {p['hora']} {brl(p['valor']):>12}  "
                 f"{p['loja']:<24} {p['pagamento']}  [{p['regra']}]")
    return "\n".join(L)


# ---------------------------------------------------------------- arquivo do dia
def arquivo(dia: date, loja_id: int = PIZZARIA) -> Path:
    return LOJAS[loja_id]["pasta"] / f"{dia}.json"


def ler_arquivo(dia: date, loja_id: int = PIZZARIA) -> dict:
    try:
        return json.loads(arquivo(dia, loja_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def gravar_arquivo(dia: date, dados: dict, loja_id: int = PIZZARIA) -> Path:
    caminho = arquivo(dia, loja_id)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(dados, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return caminho


# ---------------------------------------------------------------- envio
def enviar(api: Aliv, texto: str) -> str | None:
    """Manda para WHATSAPP_EMERSON. Devolve o motivo da falha ou None."""
    fone = dig(os.environ.get("WHATSAPP_EMERSON"))
    if not fone:
        return "variável WHATSAPP_EMERSON não definida"
    try:
        api.enviar_whatsapp(fone, texto)
    except (AlivError, OSError) as e:
        return str(e)
    return None


# ---------------------------------------------------------------- fiscal
class Fiscal:
    """Em qual CNPJ cada nota DEVE sair e em qual o ALIV VAI emitir. CNPJs só em memória.

    Regra (Emerson, 13/11/2026) — CNPJ único = CNPJ principal da loja 150:
      Pizzaria (150): tudo no CNPJ único (Pizzaria, Burguer e Pizzaria 2.0).
      Sushi (155): delivery (iFood, app, IA ou PDV com entrega) no CNPJ único;
                   balcão / PDV no CNPJ do Sushi (fiscal-config da 155).
    Quem escolhe o CNPJ na hora de emitir é o ALIV (fiscal-config + perfis da loja).
    Antes de cada nota o script prevê o CNPJ do ALIV; se não bater com a regra, não emite.
    """

    UNICO, SUSHI_NOME = "CNPJ único (Pizzaria)", "CNPJ do Sushi"

    def __init__(self, api: Aliv, loja_id: int, cnpj_unico: str):
        fc = api.get(f"/admin/api/stores/{loja_id}/fiscal-config") or {}
        fp = api.get(f"/admin/api/stores/{loja_id}/fiscal-profiles") or {}
        campos = fc.get("fields") or {}
        self.loja_id = loja_id
        self.ativo = bool(campos.get("fiscal_active"))
        self._principal = dig(campos.get("cnpj"))           # CNPJ da própria loja no ALIV
        self._unico = cnpj_unico
        self._nomes: dict[str, str] = {}
        if self._unico:
            self._nomes[self._unico] = self.UNICO
        if loja_id == SUSHI and self._principal:
            self._nomes.setdefault(self._principal, self.SUSHI_NOME)
        self._perfis = []                                   # (cnpj, nome, regras) dos perfis ativos
        for p in fp.get("profiles") or []:
            cnpj = dig(p.get("cnpj"))
            if not cnpj:
                continue
            self._nomes.setdefault(cnpj, f"perfil {p.get('name')}")
            if p.get("active"):
                self._perfis.append((cnpj, f"perfil {p.get('name')}", p.get("match_rules") or []))

    def nome(self, cnpj: str) -> str:
        return self._nomes.get(cnpj, "CNPJ desconhecido")

    def _esperado_cnpj(self, p: dict) -> str:
        if self.loja_id == SUSHI and not p.get("delivery"):
            return self._principal
        return self._unico

    def esperado(self, p: dict) -> str:
        return self.nome(self._esperado_cnpj(p))

    def previsto(self, p: dict) -> str:
        """CNPJ em que o ALIV vai emitir: perfil ativo cuja regra bate com o pedido, senão o da loja."""
        for cnpj, _nome, regras in self._perfis:
            for r in regras:
                plat = str(r.get("platform") or "").lower()
                conta = r.get("account_id")
                if plat == "delivery_proprio":        # regra do ALIV: delivery que não é iFood (app, IA, PDV)
                    if p.get("delivery") and p.get("canal") != "ifood":
                        return cnpj
                elif plat and plat == p.get("canal") and (not conta or conta == p.get("merchant")):
                    return cnpj
        return self._principal

    def bloqueio(self, p: dict) -> str | None:
        """Motivo para NÃO emitir (o ALIV emitiria no CNPJ errado), ou None."""
        esp, prev = self._esperado_cnpj(p), self.previsto(p)
        if not esp:
            return "não consegui ler o CNPJ único (fiscal-config da loja 150)"
        if prev != esp:
            return (f"o ALIV emitiria no {self.nome(prev)}, a regra pede {self.nome(esp)} — "
                    "ajustar o perfil fiscal no ALIV antes de emitir")
        return None

    def conferir(self, chave: str, p: dict) -> tuple[str, bool]:
        """(onde a nota saiu, bateu com a regra?). Usa as posições 7 a 20 da chave."""
        k = dig(chave)
        if len(k) != 44:
            return "chave ausente", False
        return self.nome(k[6:20]), k[6:20] == self._esperado_cnpj(p)


def cnpj_unico(api_loja: Aliv, loja_id: int, raw: str | None) -> str:
    """CNPJ principal da loja 150, lido ao vivo (com o login da Pizzaria). Só em memória."""
    api = api_loja if loja_id == PIZZARIA else login_loja(PIZZARIA, raw)
    if api is None:
        return ""
    return dig(((api.get(f"/admin/api/stores/{PIZZARIA}/fiscal-config") or {}).get("fields") or {}).get("cnpj"))


def post_form(api: Aliv, path: str, campos: dict, timeout: int = 120):
    boundary = uuid.uuid4().hex
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in campos.items()) + f"--{boundary}--\r\n"
    req = urllib.request.Request(BASE_URL + path, data=body.encode(), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    antigo, api.timeout = api.timeout, timeout
    try:
        status, data = api._send(req)
        if status == 401:   # sessão expirada: o POST não chegou a emitir
            api.login()
            status, data = api._send(req)
    finally:
        api.timeout = antigo
    return status, data if isinstance(data, dict) else {}


def autorizado(r: dict) -> bool:
    """Mesma regra da tela do ALIV (yr)."""
    d = r.get("data") if isinstance(r.get("data"), dict) else {}
    st = str(r.get("status_sefaz") or d.get("status_sefaz") or "").strip()
    msg = str(d.get("mensagem_sefaz") or "").lower()
    return (bool(r.get("success")) or st == "100" or "autorizado" in msg
            or str(d.get("status") or r.get("status") or "").lower() == "autorizado" or bool(r.get("chave_nfe")))


def motivo(r: dict, status: int) -> str:
    d = r.get("data") if isinstance(r.get("data"), dict) else {}
    st = str(r.get("status_sefaz") or d.get("status_sefaz") or "").strip()
    txt = r.get("message") or r.get("error") or d.get("mensagem_sefaz") or d.get("message") or ""
    if not txt:
        txt = f"HTTP {status} sem mensagem"
    return f"{st} — {txt}" if st and st not in str(txt) else str(txt)


def checar(api: Aliv, oid) -> dict:
    for tentativa in range(4):
        try:
            r = api.get(f"/admin/api/orders/{oid}/check-fiscal") or {}
        except AlivError as e:
            r = {"status": "ERRO", "message": str(e)}
        if str(r.get("status")).upper() == "AUTORIZADO" or tentativa == 3:
            return r
        time.sleep(3)
    return {}


def emitir_um(api: Aliv, p: dict) -> dict:
    """Uma emissão, sempre SEM CPF (Emerson, 12/11/2026): customer_document = " ".
    ("" faria o ALIV usar o CPF gravado no pedido.)"""
    res = {"id": p["id"], "codigo": p["codigo"], "hora": p["hora"], "valor": p["valor"],
           "pagamento": p["pagamento"], "loja": p["loja"], "tentativas": []}
    for doc, rotulo in ((" ", "sem CPF"),):
        try:
            status, r = post_form(api, f"/admin/api/orders/{p['id']}/emit-fiscal", {"customer_document": doc})
        except OSError as e:     # timeout: não reenviar às cegas — consulta o status
            status, r = 0, {"message": f"sem resposta do ALIV ({e})"}
            ck = checar(api, p["id"])
            if str(ck.get("status")).upper() == "AUTORIZADO":
                status, r = 200, {"success": True}
        res["tentativas"].append(rotulo)
        if r.get("error_code") == "LIMIT_REACHED":
            return {**res, "resultado": "LIMITE", "motivo": "LIMIT_REACHED — pacote de notas esgotado"}
        if autorizado(r):
            ck = checar(api, p["id"])
            ok = str(ck.get("status")).upper() == "AUTORIZADO"
            return {**res, "resultado": "AUTORIZADA" if ok else "ATENCAO",
                    "motivo": "" if ok else f"emitida, mas check-fiscal respondeu: {ck.get('status')} {ck.get('message') or ''}".strip()}
        m = motivo(r, status)
        if r.get("error_code") == "MISSING_PAYMENT" or re.search(r"sem o? pagamento", str(r.get("error") or ""), re.I):
            return {**res, "resultado": "REJEITADA", "motivo": f"MISSING_PAYMENT — {m}"}
        if RE_REJ_TROCO.search(m):
            return {**res, "resultado": "ATENCAO",
                    "motivo": f"{m} (bug do ALIV: borda/adicional como desconto negativo — não insistir)"}
        if status == 0:
            return {**res, "resultado": "ATENCAO", "motivo": m + " — conferir no ALIV antes de tentar de novo"}
        return {**res, "resultado": "REJEITADA", "motivo": m}
    return {**res, "resultado": "REJEITADA", "motivo": "rejeitada"}


def danfe_sem_cpf(api: Aliv, det: dict) -> bool | None:
    """Lê o cupom (DANFE) da nota e diz se saiu sem CPF ("CONSUMIDOR NÃO IDENTIFICADO").
    None quando não deu para conferir. Nada do cupom é gravado."""
    url = str(det.get("fiscal_url") or "")
    if not url:
        return None
    url = url if url.startswith("http") else BASE_URL + url
    try:
        with api.opener.open(urllib.request.Request(url), timeout=60) as r:
            raw = r.read()
        if raw[:4] != b"%PDF":
            return None
        texto = subprocess.run(["pdftotext", "-", "-"], input=raw, capture_output=True,
                               timeout=60).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None
    t = sem_acento(texto)
    if "consumidor nao identificado" in t:
        return True
    if re.search(r"consumidor\s*-\s*(cpf|cnpj)", t):
        return False
    return None


def texto_emissao(dia: date, resumo: dict, dry: bool, loja_id: int = PIZZARIA) -> str:
    rs = resumo["resultados"]
    aut = [r for r in rs if r["resultado"] == "AUTORIZADA"]
    rej = [r for r in rs if r["resultado"] == "REJEITADA"]
    aten = [r for r in rs if r["resultado"] == "ATENCAO"]
    titulo = "SIMULAÇÃO (dry-run) — " if dry else ""
    L = [f"*{titulo}{LOJAS[loja_id]['assunto']} — {dm(dia)} — resultado*", ""]
    if dry:
        sim = [r for r in rs if r["resultado"] == "SIMULADA"]
        L.append(f"Seriam emitidas {len(sim)} notas / {brl(_soma(sim))} (nenhum POST feito).")
        for perfil in sorted({r['perfil_esperado'] for r in sim}):
            g = [r for r in sim if r["perfil_esperado"] == perfil]
            L.append(f"• {perfil}: {len(g)} / {brl(_soma(g))}")
        if aten:
            L += ["", f"*Travadas (o ALIV emitiria no CNPJ errado) — {len(aten)} / {brl(_soma(aten))}*"]
            for r in aten:
                L.append(f"• #{r['codigo']} {r['hora']} {brl(r['valor'])} — {r['loja']} — {r['motivo']}")
    else:
        L.append(f"*Autorizadas — {len(aut)} / {brl(_soma(aut))}*")
        for perfil in sorted({r.get("perfil_emitido", "?") for r in aut}):
            g = [r for r in aut if r.get("perfil_emitido") == perfil]
            L.append(f"• {perfil}: {len(g)} / {brl(_soma(g))}")
        com_cpf = [r for r in aut if r.get("sem_cpf") is False]
        if com_cpf:
            L.append(f"⚠ {len(com_cpf)} nota(s) saíram COM CPF: " + ", ".join(f"#{r['codigo']}" for r in com_cpf))
        nao_conf = [r for r in aut if "sem_cpf" in r and r["sem_cpf"] is None]
        if nao_conf:
            L.append(f"⚠ {len(nao_conf)} nota(s) de pedido com CPF: não consegui ler o cupom para conferir: "
                     + ", ".join(f"#{r['codigo']}" for r in nao_conf))
        errados = [r for r in aut if r.get("perfil_ok") is False]
        if errados:
            L.append(f"⚠ {len(errados)} nota(s) saíram no CNPJ errado: "
                     + ", ".join(f"#{r['codigo']} ({r['perfil_emitido']}, esperado {r['perfil_esperado']})" for r in errados))
        L += ["", f"*Rejeitadas — {len(rej)} / {brl(_soma(rej))}*"]
        for r in rej:
            L.append(f"• #{r['codigo']} {r['hora']} {brl(r['valor'])} — {r['pagamento']} — {r['motivo']}")
        if rej:
            cont: dict = {}
            for r in rej:
                cont[r["motivo"]] = cont.get(r["motivo"], 0) + 1
            m, n = max(cont.items(), key=lambda x: x[1])
            L.append(f"Maior motivo: {m} ({n}x)")
        L += ["", f"*ATENÇÃO — {len(aten)}*"]
        for r in aten:
            L.append(f"• #{r['codigo']} {r['hora']} {brl(r['valor'])} — {r['pagamento']} — {r['motivo']}")
        if not aten:
            L.append("• nada")
    for aviso in resumo.get("avisos", []):
        L += ["", f"⚠ {aviso}"]
    return "\n".join(L)


# ---------------------------------------------------------------- comandos
def login_loja(loja_id: int, raw: str | None) -> Aliv | None:
    """Aliv logado na loja, ou None se faltam as variáveis (avisa no stderr)."""
    var_u, var_p = LOJAS[loja_id]["env"]
    user, pwd = os.environ.get(var_u), os.environ.get(var_p)
    if not user or not pwd:
        print(f"ERRO: defina {var_u} e {var_p} nas variáveis de ambiente ({LOJAS[loja_id]['nome']}).",
              file=sys.stderr)
        return None
    api = Aliv(user, pwd, raw_dir=Path(raw) / LOJAS[loja_id]["slug"] if raw else None)
    api.login()
    return api


def listar_loja(api: Aliv, loja_id: int, dia: date, dry: bool) -> int:
    col = coletar(api, dia, loja_id)
    assunto, corpo = texto_lista(dia, col, loja_id)
    print(assunto + "\n")
    print(corpo)
    print("\nDETALHE\n" + detalhe_texto(col))
    if dry:
        print(f"\nDRY-RUN ({LOJAS[loja_id]['nome']}): nada gravado nem enviado.", file=sys.stderr)
        return 0
    dados = ler_arquivo(dia, loja_id)
    dados.update({"data": dia.isoformat(), "loja": loja_id,
                  "lista": {"gerada_em": datetime.now(TZ).isoformat(timespec="seconds"), **col}})
    caminho = gravar_arquivo(dia, dados, loja_id)
    print(f"\nArquivo: {caminho.relative_to(PASTA.parent.parent)}")
    falha = enviar(api, corpo)
    if falha:
        print(f"WHATSAPP ({LOJAS[loja_id]['nome']}): não enviado — {falha}", file=sys.stderr)
        return 3
    print(f"WHATSAPP ({LOJAS[loja_id]['nome']}): lista enviada.", file=sys.stderr)
    return 0


def cmd_listar(lojas: list[int], dia: date, dry: bool, raw: str | None) -> int:
    """Uma lista por loja. Erro numa loja não impede a outra."""
    codigos = []
    for n, loja_id in enumerate(lojas):
        if n:
            print("\n" + "=" * 60 + "\n")
        try:
            api = login_loja(loja_id, raw)
            codigos.append(2 if api is None else listar_loja(api, loja_id, dia, dry))
        except (AlivError, OSError) as e:
            print(f"{LOJAS[loja_id]['assunto']} — {dm(dia)} — ERRO no ALIV\n\n{e}")
            codigos.append(1)
    for c in (1, 2, 3):
        if c in codigos:
            return c
    return 0


def cmd_emitir(api: Aliv, loja_id: int, dia: date, dry: bool, limite: int, raw: str | None = None,
               enviar_whats: bool = True, resumos: list | None = None, pular: set | None = None) -> int:
    dados = ler_arquivo(dia, loja_id)
    aprovada = dados.get("lista")
    avisos = []
    col = coletar(api, dia, loja_id)              # estado ao vivo
    vivos = {p["id"]: p for p in col["pedidos"]}
    if not aprovada:
        avisos.append(f"Sem lista salva de {dm(dia)} ({LOJAS[loja_id]['nome']}): usei a lista gerada agora.")
        ids_aprovados = [p["id"] for p in col["pedidos"] if p["grupo"] == "EMITIR"]
    else:
        ids_aprovados = [p["id"] for p in aprovada.get("pedidos", []) if p["grupo"] == "EMITIR"]

    fila, pulados = [], []
    for oid in ids_aprovados:
        p = vivos.get(oid)
        if p is None:
            pulados.append(f"{oid}: não está mais pendente (já emitido, cancelado ou reaberto)")
        elif p["grupo"] != "EMITIR":
            pulados.append(f"#{p['codigo']}: agora está em {p['grupo']} ({p['regra']})")
        elif pular and oid in pular:                # já tentado nesta noite (rodada anterior)
            continue
        else:
            fila.append(p)
    novos = [p for p in col["pedidos"] if p["grupo"] == "EMITIR" and p["id"] not in set(ids_aprovados)]
    if novos:
        avisos.append(f"{len(novos)} pedido(s) novos que não estavam na lista aprovada NÃO foram emitidos: "
                      + ", ".join(f"#{p['codigo']}" for p in novos))
    if pulados:
        avisos.append("Saíram da fila: " + "; ".join(pulados))
    if len(fila) > limite:
        avisos.append(f"Fila com {len(fila)} notas: só as primeiras {limite} entram nesta execução. Rode de novo para o resto.")
        fila = fila[:limite]

    fiscal = Fiscal(api, loja_id, cnpj_unico(api, loja_id, raw))
    if not fiscal.ativo:
        avisos.append(f"fiscal_active = false no fiscal-config da loja {loja_id}.")

    resultados, interrompido = [], False
    for i, p in enumerate(fila, 1):
        base = {"perfil_esperado": fiscal.esperado(p)}
        trava = fiscal.bloqueio(p)
        if trava:                                   # não emite: o ALIV usaria o CNPJ errado
            r = {"id": p["id"], "codigo": p["codigo"], "hora": p["hora"], "valor": p["valor"],
                 "pagamento": p["pagamento"], "loja": p["loja"], "resultado": "ATENCAO",
                 "motivo": "NÃO EMITIDA — " + trava}
            print(f"[{i}/{len(fila)}] #{p['codigo']} {brl(p['valor'])} → não emitida: {trava}", file=sys.stderr)
        elif dry:
            r = {"id": p["id"], "codigo": p["codigo"], "hora": p["hora"], "valor": p["valor"],
                 "pagamento": p["pagamento"], "loja": p["loja"], "resultado": "SIMULADA", "motivo": ""}
        else:
            r = emitir_um(api, p)
            if r["resultado"] == "AUTORIZADA":
                try:
                    det = api.get(f"/admin/api/orders/{p['id']}")
                    det = det.get("order", det) if isinstance(det, dict) else {}
                    r["perfil_emitido"], r["perfil_ok"] = fiscal.conferir(det.get("fiscal_key"), p)
                    if dig(det.get("customer_document")):      # pedido tem CPF: confere no cupom
                        r["sem_cpf"] = danfe_sem_cpf(api, det)
                except AlivError as e:
                    r["perfil_emitido"], r["perfil_ok"] = f"não conferido ({e})", None
            print(f"[{i}/{len(fila)}] #{p['codigo']} {brl(p['valor'])} → {r['resultado']} {r.get('motivo', '')}",
                  file=sys.stderr)
            time.sleep(1)
        resultados.append({**r, **base})
        if r["resultado"] == "LIMITE":
            interrompido = True
            avisos.insert(0, f"LIMIT_REACHED na nota {i} de {len(fila)}: pacote de notas esgotado. "
                             "Emissão PARADA — falar com o suporte do ALIV.")
            break

    resumo = {"executada_em": datetime.now(TZ).isoformat(timespec="seconds"), "dry_run": dry,
              "resultados": resultados, "avisos": avisos}
    texto = texto_emissao(dia, resumo, dry, loja_id)
    print(texto)
    if resumos is not None:
        resumos.append(resumo)
    if dry:
        print("\nDRY-RUN: nenhum POST, nada gravado nem enviado.", file=sys.stderr)
        return 0
    dados.setdefault("data", dia.isoformat())
    dados.setdefault("loja", loja_id)
    dados.setdefault("emissoes", []).append(resumo)
    caminho = gravar_arquivo(dia, dados, loja_id)
    print(f"\nArquivo: {caminho.relative_to(PASTA.parent.parent)}")
    falha = enviar(api, texto) if enviar_whats else None
    if falha:
        print(f"WHATSAPP: não enviado — {falha}", file=sys.stderr)
    if interrompido:
        return 4
    return 3 if falha else 0


# ---------------------------------------------------------------- PDF do dia (Emerson, 18/11/2026)
PASTA_PDF = PASTA / "pdf"


def _ultimos_resultados(dados: dict) -> dict:
    """id → último resultado de emissão do dia (de todas as execuções gravadas)."""
    res = {}
    for em in dados.get("emissoes") or []:
        if em.get("dry_run"):
            continue
        for r in em.get("resultados") or []:
            if "id" in r:
                res[r["id"]] = r
    return res


# Folha no formato do iPad, deitada (proporção 2360×1640, a mesma do painel semanal).
CSS_IPAD = """
@page { size: 300mm 208.5mm; margin: 0 }
.pagina { width: 300mm; height: 208.5mm; padding: 9mm 11mm 14mm }
.cols { display: flex; gap: 6mm; align-items: flex-start }
.col { flex: 1; min-width: 0 }
.cols table { font-size: 7.6pt }
.cols td { padding: 1.2mm 1.3mm }
.cols th { padding: 1.2mm 1.3mm }
h1 { margin: 2.5mm 0 1mm }
.cards { margin: 1mm 0 2mm }
.pagina > .dagua { width: 100mm; height: 100mm }
"""


def html_pdf_dia(dia: date, gerado: datetime) -> str:
    from diaristas import CSS, EMPRESA, CNPJ_EMPRESA, DIAS_CURTO, _esc, _logo_src
    logo = _logo_src()
    dia_txt = f"{dia:%d/%m/%Y} ({DIAS_CURTO[dia.weekday()]})"
    timbre = (f'<img class="dagua" src="{logo}">' if logo else '') + (
        f'<div class="timbre"><b>TILI</b>&nbsp;Pizza · Burguer · Sushi &nbsp;·&nbsp; {EMPRESA} · CNPJ {CNPJ_EMPRESA}'
        f' &nbsp;·&nbsp; Porto Seguro-BA &nbsp;·&nbsp; WhatsApp&nbsp;<b>(73) 99917-9941</b></div>')

    def topo(rel: str) -> str:
        return timbre + f"""<div class="topo">{f'<img src="{logo}">' if logo else ''}
<div class="marca"><div class="nome">TILI · NFC-e</div><div class="emp">Tili Pizzaria (loja 150) e Tili Sushi (loja 155)</div>
<div class="rel">{rel}</div><div class="per">Dia dos pedidos: {dia_txt}</div></div>
<div class="dir">Gerado em <b>{gerado:%d/%m/%Y %H:%M}</b><br>Fonte: ALIV Hub<br>Notas sem CPF do cliente</div></div>"""

    lojas = []
    for loja_id, cfg in LOJAS.items():
        dados = ler_arquivo(dia, loja_id)
        if not dados.get("lista"):
            continue
        lista = dados["lista"]
        ultimos = _ultimos_resultados(dados)
        peds = {p["id"]: p for p in lista.get("pedidos", [])}
        aut = [{**peds.get(i, {}), **r} for i, r in ultimos.items() if r.get("resultado") == "AUTORIZADA"]
        rej = [{**peds.get(i, {}), **r} for i, r in ultimos.items() if r.get("resultado") == "REJEITADA"]
        att = [{**peds.get(i, {}), **r} for i, r in ultimos.items() if r.get("resultado") in ("ATENCAO", "LIMITE")]
        att += [p for p in lista.get("pedidos", []) if p["grupo"] == "ATENCAO" and p["id"] not in ultimos]
        pend = [p for p in lista.get("pedidos", []) if p["grupo"] == "EMITIR" and p["id"] not in ultimos]
        nao = [p for p in lista.get("pedidos", []) if p["grupo"] == "NAO_EMITIR"]
        lojas.append({"id": loja_id, "nome": cfg["nome"], "aut": aut, "rej": rej, "att": att, "pend": pend,
                      "nao": nao, "cont": lista.get("contagem", {})})
    if not lojas:
        raise RuntimeError(f"sem lista gravada de {dm(dia)}")

    todas_aut = [r for l in lojas for r in l["aut"]]
    problemas = sum(len(l["rej"]) + len(l["att"]) + len(l["pend"]) for l in lojas)
    linhas = ""
    for l in lojas:
        por = {}
        for r in l["aut"]:
            por[r.get("perfil_emitido") or "?"] = por.get(r.get("perfil_emitido") or "?", 0) + 1
        cnpjs = " · ".join(f"{_esc(k)}: {v}" for k, v in sorted(por.items())) or "—"
        linhas += f"""<tr><td><b>{_esc(l["nome"])}</b></td><td class="n"><b>{len(l["aut"])}</b></td>
<td class="n"><b>{brl(_soma(l["aut"]))}</b></td><td class="cin">{cnpjs}</td><td class="n">{len(l["rej"]) or '—'}</td>
<td class="n">{(len(l["att"]) + len(l["pend"])) or '—'}</td><td class="n">{len(l["nao"])} <span class="pq">{brl(_soma(l["nao"]))}</span></td>
<td class="n">{l["cont"].get("ja_emitidos", 0)}</td><td class="n">{l["cont"].get("cancelados", 0)}</td></tr>"""
    linhas += f"""<tr class="tot"><td>TOTAL</td><td class="n">{len(todas_aut)}</td><td class="n ver">{brl(_soma(todas_aut))}</td>
<td></td><td class="n">{sum(len(l["rej"]) for l in lojas) or '—'}</td><td class="n">{sum(len(l["att"]) + len(l["pend"]) for l in lojas) or '—'}</td>
<td class="n">{sum(len(l["nao"]) for l in lojas)}</td><td class="n">{sum(l["cont"].get("ja_emitidos", 0) for l in lojas)}</td>
<td class="n">{sum(l["cont"].get("cancelados", 0) for l in lojas)}</td></tr>"""

    aten = ""
    itens = [(l["nome"], "Rejeitada", r) for l in lojas for r in l["rej"]] + \
            [(l["nome"], "Não emitida", r) for l in lojas for r in l["att"]] + \
            [(l["nome"], "Pendente", r) for l in lojas for r in l["pend"]]
    for nome, tipo, r in itens[:8]:
        motivo = r.get("motivo") or r.get("regra") or ("ainda não emitida" if tipo == "Pendente" else "")
        aten += f"""<tr><td>{_esc(nome.replace("Tili ", ""))}</td><td><b>#{_esc(r.get("codigo", ""))}</b></td><td>{_esc(r.get("hora", ""))}</td>
<td class="n">{brl(float(r.get("valor") or 0))}</td><td class="pq">{_esc(r.get("pagamento", ""))[:40]}</td>
<td>{tipo}: {_esc(motivo)[:110]}</td></tr>"""
    if len(itens) > 8:
        aten += f'<tr><td colspan="6" class="cin">+ {len(itens) - 8} itens (ver arquivo do dia)</td></tr>'
    bloco_aten = (f"""<div class="sec" style="margin-top:3mm">PENDENTES — PRECISAM DA SUA ATENÇÃO ({len(itens)})</div>
<table><tr><th>LOJA</th><th>PEDIDO</th><th>HORA</th><th class="n">VALOR</th><th>PAGAMENTO</th><th>O QUE ACONTECEU</th></tr>{aten}</table>"""
                  if itens else '<div class="av" style="margin-top:3mm">Nenhuma nota rejeitada, travada ou pendente. ✓</div>')

    formas = ["Pix", "Crédito", "Débito", "Vale", "Online", "Misto"]

    def forma(pag: str) -> str:
        nomes = {"pix": "Pix", "pix_online": "Pix", "credito": "Crédito", "debito": "Débito",
                 "vale": "Vale", "ifood_online": "Online"}
        ts = {nomes.get(tipo_pagamento(n)) for n, _ in partes_pagamento(pag)} - {None}
        return ts.pop() if len(ts) == 1 else ("Misto" if ts else "Misto")

    origem = ""
    for l in lojas:
        grupos: dict = {}
        for r in l["aut"]:
            g = grupos.setdefault(r.get("loja") or "?", {"n": 0, "v": 0.0, **{f: 0 for f in formas}})
            g["n"] += 1
            g["v"] += float(r.get("valor") or 0)
            g[forma(r.get("pagamento") or "")] += 1
        for k, g in sorted(grupos.items(), key=lambda x: ORDEM_LOJAS.index(x[0]) if x[0] in ORDEM_LOJAS else 99):
            cols = "".join(f'<td class="n">{g[f] or "<span class=cin>—</span>"}</td>' for f in formas)
            origem += f"""<tr><td>{_esc(l["nome"].replace("Tili ", ""))}</td><td>{_esc(k)}</td><td class="n"><b>{g["n"]}</b></td>
<td class="n"><b>{brl(g["v"])}</b></td>{cols}</tr>"""
    tot_f = {f: sum(1 for r in todas_aut if forma(r.get("pagamento") or "") == f) for f in formas}
    origem += (f'<tr class="tot"><td>TOTAL</td><td></td><td class="n">{len(todas_aut)}</td>'
               f'<td class="n ver">{brl(_soma(todas_aut))}</td>'
               + "".join(f'<td class="n">{tot_f[f] or "—"}</td>' for f in formas) + "</tr>")

    nao = ""
    for l in lojas:
        regras: dict = {}
        for p in l["nao"]:
            n, v = regras.get(p["regra"], (0, 0.0))
            regras[p["regra"]] = (n + 1, v + p["valor"])
        for k, (n, v) in sorted(regras.items()):
            nao += f'<tr><td>{_esc(l["nome"].replace("Tili ", ""))}</td><td>{_esc(k)}</td><td class="n">{n}</td><td class="n">{brl(v)}</td></tr>'

    paginas = [f"""<div class="pagina">{topo("Resumo da emissão de NFC-e")}
<h1>Notas fiscais do dia <span class="tag">{dm(dia)}</span></h1>
<div class="cards"><div class="card"><div class="r">NOTAS EMITIDAS</div><div class="v">{len(todas_aut)}</div></div>
<div class="card"><div class="r">PENDENTES</div><div class="v">{problemas}</div></div>
<div class="card"><div class="r">NÃO EMITIDAS (REGRA)</div><div class="v">{sum(len(l["nao"]) for l in lojas)}</div></div>
<div class="card total"><div class="r">VALOR EMITIDO</div><div class="v">{brl(_soma(todas_aut))}</div></div></div>
<div class="sec">POR LOJA</div>
<table><tr><th>LOJA</th><th class="n">EMITIDAS</th><th class="n">VALOR</th><th>CNPJ</th><th class="n">REJEIT.</th>
<th class="n">PENDENTES</th><th class="n">NÃO EMITIR</th><th class="n">JÁ TINHAM NOTA</th><th class="n">CANCEL.</th></tr>{linhas}</table>
<div class="cols" style="margin-top:2mm"><div class="col">
<div class="sec">EMITIDAS POR ORIGEM E FORMA DE PAGAMENTO (QTD. DE NOTAS)</div>
<table><tr><th>LOJA</th><th>ORIGEM</th><th class="n">NOTAS</th><th class="n">VALOR</th>
{"".join(f'<th class="n">{f.upper()}</th>' for f in formas)}</tr>{origem}</table>
</div><div class="col">
<div class="sec">NÃO EMITIDAS PELA REGRA</div>
<table><tr><th>LOJA</th><th>MOTIVO</th><th class="n">PEDIDOS</th><th class="n">VALOR</th></tr>{nao or '<tr><td colspan="4" class="cin">nenhum</td></tr>'}</table>
{bloco_aten}
</div></div>
<div class="nota">Regras: emite Pix, cartão, vale e pagamento online (exceto online do iFood Tili Pizzaria); dinheiro puro nunca;
fiado, carteira e Conta Func. vão para atenção. CNPJ único (Pizzaria): Pizzaria, Burguer, 2.0 e delivery do Sushi;
CNPJ do Sushi: balcão e PDV do Sushi. "Já tinham nota" = emitidas antes (caixa).</div></div>"""]

    return f"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8">
<title>NFC-e {dia:%d-%m-%Y}</title><style>{CSS}{CSS_IPAD}</style></head><body>{''.join(paginas)}</body></html>"""


def gerar_pdf_dia(dia: date) -> Path:
    from diaristas import html_para_pdf
    PASTA_PDF.mkdir(parents=True, exist_ok=True)
    return html_para_pdf(html_pdf_dia(dia, datetime.now(TZ)), PASTA_PDF / f"NFC-e_{dia:%d-%m-%Y}.pdf")


def auto_loja(api: Aliv, loja_id: int, dia: date, dry: bool, raw: str | None) -> tuple[int, str]:
    """Lista do dia + emissão de tudo o que é EMITIR, sem esperar comando (Emerson, 16/11/2026).
    Emite em rodadas de até 200 (uma nota por vez), para em LIMIT_REACHED, mantém a trava de CNPJ.
    Devolve (código, texto do resultado). Quem envia é cmd_auto (PDF do dia; texto só se o PDF falhar)."""
    nome = LOJAS[loja_id]["nome"]
    col = coletar(api, dia, loja_id)
    _assunto, corpo_lista = texto_lista(dia, col, loja_id)
    if not dry:
        dados = ler_arquivo(dia, loja_id)
        dados.update({"data": dia.isoformat(), "loja": loja_id, "automatica": True,
                      "lista": {"gerada_em": datetime.now(TZ).isoformat(timespec="seconds"), **col}})
        gravar_arquivo(dia, dados, loja_id)
    resumos: list = []
    tentados: set = set()                            # cada pedido é tentado uma vez só por execução
    codigo = 0
    for rodada in range(1, 6):                       # 5 × 200 = até 1.000 notas por loja e dia
        n_antes = len(resumos)
        codigo = cmd_emitir(api, loja_id, dia, dry, MAX_POR_EXECUCAO, raw, enviar_whats=False,
                            resumos=resumos, pular=tentados)
        if len(resumos) > n_antes:
            tentados.update(r["id"] for r in resumos[-1]["resultados"] if "id" in r)
        if codigo == 4 or dry or len(resumos) == n_antes:
            break
        feitos = resumos[-1]["resultados"]
        if len(feitos) < MAX_POR_EXECUCAO:
            break
    resultados = [r for rs in resumos for r in rs["resultados"]]
    avisos = [a for a in (resumos[0]["avisos"] if resumos else [])
              if not a.startswith(("Fila com", "Sem lista salva"))]
    avisos += [a for rs in resumos[1:] for a in rs["avisos"] if a.startswith("LIMIT_REACHED")]
    total = {"resultados": resultados, "avisos": avisos}
    texto = texto_emissao(dia, total, dry, loja_id).replace("— resultado*", "— emissão automática*", 1)
    ini = corpo_lista.find("*NÃO EMITIR")
    fim = corpo_lista.find("Responda ")
    if ini >= 0:
        texto += "\n\n— Da lista do dia —\n" + corpo_lista[ini:fim if fim > ini else None].rstrip()
    aut = [r for r in resultados if r["resultado"] == "AUTORIZADA"]
    print("\n" + "=" * 60)
    print(f"{LOJAS[loja_id]['assunto']} — {dm(dia)} — {len(aut)} emitidas / {brl(_soma(aut))} (automática)\n")
    print(texto)
    if dry:
        print(f"\nDRY-RUN ({nome}): nada emitido, gravado ou enviado.", file=sys.stderr)
        return 0, texto
    return codigo, texto


def enviar_pdf(api: Aliv, pdf: Path, legenda: str) -> str | None:
    """Manda o PDF para WHATSAPP_EMERSON. Devolve o motivo da falha ou None."""
    fone = dig(os.environ.get("WHATSAPP_EMERSON"))
    if not fone:
        return "variável WHATSAPP_EMERSON não definida"
    try:
        api.enviar_whatsapp(fone, legenda, arquivo=pdf)
    except (AlivError, OSError) as e:
        return str(e)
    return None


def cmd_auto(lojas: list[int], dia: date, dry: bool, raw: str | None) -> int:
    """Emite as lojas e manda UM PDF do dia (Emerson, 18/11/2026). Se o PDF falhar, manda os textos."""
    codigos, textos, apis = [], {}, {}
    for loja_id in lojas:
        try:
            api = login_loja(loja_id, raw)
            if api is None:
                codigos.append(2)
                continue
            apis[loja_id] = api
            c, textos[loja_id] = auto_loja(api, loja_id, dia, dry, raw)
            codigos.append(c)
        except (AlivError, OSError) as e:
            print(f"{LOJAS[loja_id]['assunto']} — {dm(dia)} — ERRO no ALIV\n\n{e}")
            codigos.append(1)
    if not dry and apis:
        remetente = apis.get(PIZZARIA) or next(iter(apis.values()))
        pdf, falha = None, None
        try:
            pdf = gerar_pdf_dia(dia)
            print(f"\nPDF: {pdf.relative_to(PASTA.parent.parent)}")
        except Exception as e:                       # sem PDF: manda os textos, como antes
            print(f"PDF: não gerado — {e}", file=sys.stderr)
        if pdf:
            falha = enviar_pdf(remetente, pdf, f"NFC-e Tili — {dm(dia)}")
            print(f"WHATSAPP: PDF {'não enviado — ' + falha if falha else 'enviado'}.", file=sys.stderr)
        if not pdf or falha:
            falha_texto = None
            for loja_id, texto in textos.items():
                f2 = enviar(apis[loja_id], texto)
                print(f"WHATSAPP ({LOJAS[loja_id]['nome']}): texto {'não enviado — ' + f2 if f2 else 'enviado'}.",
                      file=sys.stderr)
                falha_texto = falha_texto or f2
            if falha_texto:
                codigos.append(3)
    for c in (4, 1, 2, 3):
        if c in codigos:
            return c
    return 0


def loja_arg(v: str) -> int:
    v = v.strip().lower()
    for lid, cfg in LOJAS.items():
        if v in (str(lid), cfg["slug"]):
            return lid
    raise argparse.ArgumentTypeError("use pizzaria (150) ou sushi (155)")


def main() -> int:
    ap = argparse.ArgumentParser(description="NFC-e da Tili Pizzaria (150) e Tili Sushi (155): listar e emitir")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("listar", help="lista do dia por loja (não emite)")
    pl.add_argument("--data", help="AAAA-MM-DD (padrão: hoje; antes das 04:00, ontem)")
    pl.add_argument("--loja", type=loja_arg, help="pizzaria/150 ou sushi/155 (padrão: as duas)")
    pl.add_argument("--dry-run", action="store_true", help="não grava nem envia WhatsApp")
    pe = sub.add_parser("emitir", help="emite a lista aprovada do dia de uma loja")
    pe.add_argument("--data", required=True, help="AAAA-MM-DD da lista aprovada")
    pe.add_argument("--loja", type=loja_arg, required=True, help="pizzaria/150 ou sushi/155")
    pe.add_argument("--dry-run", action="store_true", help="não faz POST, só mostra")
    pe.add_argument("--limite", type=int, default=MAX_POR_EXECUCAO, help="máximo de notas (até 200)")
    pa = sub.add_parser("auto", help="lista + emite tudo o que é EMITIR (Rotina, sem esperar comando)")
    pa.add_argument("--data", help="AAAA-MM-DD (padrão: hoje; antes das 04:00, ontem)")
    pa.add_argument("--loja", type=loja_arg, help="pizzaria/150 ou sushi/155 (padrão: as duas)")
    pa.add_argument("--dry-run", action="store_true", help="não emite, não grava, não envia")
    pp = sub.add_parser("pdf", help="gera (e com --enviar, manda) o PDF do dia a partir dos arquivos gravados")
    pp.add_argument("--data", required=True, help="AAAA-MM-DD")
    pp.add_argument("--enviar", action="store_true", help="manda o PDF para WHATSAPP_EMERSON")
    for p in (pl, pe, pa, pp):
        p.add_argument("--raw", metavar="PASTA", help="salva as respostas cruas do ALIV (não commitar)")
    args = ap.parse_args()

    dia = date.fromisoformat(args.data) if args.data else hoje_operacional(datetime.now(TZ))
    if args.cmd == "pdf":
        pdf = gerar_pdf_dia(dia)
        print(f"PDF: {pdf.relative_to(PASTA.parent.parent)}")
        if args.enviar:
            api = login_loja(PIZZARIA, args.raw)
            falha = enviar_pdf(api, pdf, f"NFC-e Tili — {dm(dia)}") if api else "sem login da Pizzaria"
            print(f"WHATSAPP: PDF {'não enviado — ' + falha if falha else 'enviado'}.", file=sys.stderr)
            return 3 if falha else 0
        return 0
    if args.cmd == "auto":
        return cmd_auto([args.loja] if args.loja else list(LOJAS), dia, args.dry_run, args.raw)
    if args.cmd == "listar":
        return cmd_listar([args.loja] if args.loja else list(LOJAS), dia, args.dry_run, args.raw)
    try:
        api = login_loja(args.loja, args.raw)
        if api is None:
            return 2
        return cmd_emitir(api, args.loja, dia, args.dry_run, max(1, min(args.limite, MAX_POR_EXECUCAO)), args.raw)
    except (AlivError, OSError) as e:
        print(f"{LOJAS[args.loja]['assunto']} — {dm(dia)} — ERRO no ALIV\n\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
