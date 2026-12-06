#!/usr/bin/env python3
"""Despesas da Tili pelo WhatsApp dos relatórios (final 3203) — só leitura.

A equipe manda a foto do comprovante no grupo "Tili — Despesas" ou no PRIVADO do número
dos relatórios (3203), com a palavra DESPESA ou ENTRADA na legenda (ou manda "DESPESA ..."
em texto e as fotos logo depois). O script lê essas conversas direto na Evolution da Tili
(monitor/evolution_ler.py), separa as mensagens, baixa as fotos e grava
monitor/despesas/AAAA-MM-DD.json.

- DESPESA = compra paga na hora (cupom, recibo): a Rotina lança conta paga + estoque.
- ENTRADA = aviso de mercadoria que chegou com nota de fornecedor: a Rotina só confere se a
  nota já está no ALIV (ela entra sozinha pela SEFAZ); não lança de novo.

No privado só vale quem está em DESPESAS_REMETENTES; no grupo, qualquer participante.
Não usa o ALIV (desde 06/12/2026 o 3203 não está mais no chat do ALIV). Com --whatsapp,
manda só o resumo para WHATSAPP_EMERSON pelo 3203 (monitor.Aliv.enviar_whatsapp).
Não responde ninguém, nem no grupo nem no privado.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import Aliv, AlivError  # noqa: E402
from evolution_ler import Evolution, mesmo_fone  # noqa: E402

TZ = ZoneInfo("America/Bahia")
PASTA = Path(__file__).resolve().parent / "despesas"
PALAVRA = re.compile(r"\b(DESPESAS?|ENTRADAS?)\b")
GRUPO = ("tili", "despesas")            # nome do grupo lido (além dos privados)
JANELA_FOTOS = timedelta(minutes=10)   # fotos que chegam depois do texto "DESPESA"
TIPOS_MIDIA = {"image", "document"}


def normaliza(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).upper()


def eh_despesa(texto: str) -> bool:
    return bool(PALAVRA.search(normaliza(texto)))


def tipo_de(texto: str) -> str:
    """'entrada' se a legenda só fala em ENTRADA; 'despesa' se tiver DESPESA."""
    t = normaliza(texto)
    return "despesa" if re.search(r"\bDESPESAS?\b", t) else "entrada"


def valor_de(texto: str) -> float | None:
    """'DESPESA gás 120,50' → 120.5 · 'R$ 1.234,00' → 1234.0. Pega o 1º valor."""
    t = re.sub(r"(?i)despesas?|entradas?", " ", texto or "")
    m = re.search(r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?![\d.,]*\d)", t)
    if not m:
        return None
    v = m.group(1)
    if "," in v or re.fullmatch(r"\d{1,3}(?:\.\d{3})+", v):   # vírgula decimal / milhar
        v = v.replace(".", "").replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return None


def descricao_de(texto: str) -> str:
    t = re.sub(r"(?i)\b(despesas?|entradas?)\b[:\-\s]*", "", texto or "").strip()
    return re.sub(r"\s+", " ", t)[:200]


def tem_midia(msg: dict) -> bool:
    return msg.get("tipo") in TIPOS_MIDIA and bool(msg.get("id"))


def mascara(phone: str) -> str:
    return f"…{phone[-4:]}" if phone else "?"


def slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", normaliza(s)).strip("-").lower()
    return s[:20] or "sem-nome"


# ------------------------------------------------------------------ coleta
def ler_remetentes(texto: str) -> dict[str, str]:
    """'5573999943046=Josué Ruas,73988190252=Thiago' → {'557399943046': 'Josué Ruas', ...}.
    Aceita com ou sem 55 e com ou sem o 9 (o ALIV guarda sem o 9)."""
    out: dict[str, str] = {}
    for item in texto.split(","):
        num, _, nome = item.partition("=")
        p = re.sub(r"\D", "", num)
        if not p:
            continue
        if len(p) in (10, 11):
            p = "55" + p
        if len(p) == 13 and p.startswith("55") and p[4] == "9":
            p = p[:4] + p[5:]
        out[p] = nome.strip()
    return out


def despesas_da_conversa(phone: str, nome: str, msgs: list[dict], origem: str = "privado") -> list[dict]:
    """msgs = mensagens RECEBIDAS de uma pessoa (formato de evolution_ler), em ordem de horário."""
    achadas: list[dict] = []
    aberta: dict | None = None
    for m in msgs:
        dt = m["quando"]
        corpo = m.get("texto") or ""
        foto = {"wamid": m.get("id"), "tipo": m.get("tipo"), "mime": m.get("mime") or ""}
        if eh_despesa(corpo):
            aberta = {
                "wamid": m.get("id"), "id": m.get("id"), "data": dt.date().isoformat(),
                "hora": dt.strftime("%H:%M"), "remetente": nome or mascara(phone),
                "telefone": mascara(phone), "origem": origem, "tipo": tipo_de(corpo),
                "texto": corpo.strip()[:300],
                "descricao": descricao_de(corpo), "valor": valor_de(corpo),
                "fotos": [], "_dt": dt, "_phone": phone,
            }
            achadas.append(aberta)
            if tem_midia(m):
                aberta["fotos"].append(foto)
            continue
        # foto/documento sem legenda logo depois de um "DESPESA"/"ENTRADA" em texto
        if aberta and tem_midia(m) and not corpo.strip() and dt - aberta["_dt"] <= JANELA_FOTOS:
            aberta["fotos"].append(foto)
        elif corpo.strip():
            aberta = None
    return achadas


def coletar(ev: Evolution, remetentes: dict[str, str], desde: datetime) -> tuple[list[dict], int, bool]:
    """Lê os privados dos remetentes autorizados e o grupo. Devolve (despesas, conversas lidas, achou o grupo)."""
    novas: list[dict] = []
    conversas = 0
    for phone, nome in remetentes.items():
        msgs, vistos = [], set()
        for jid in ev.enderecos(phone):
            for m in ev.mensagens(jid, desde):
                if not m["de_mim"] and m["id"] not in vistos:
                    vistos.add(m["id"])
                    msgs.append(m)
        conversas += 1
        novas += despesas_da_conversa(phone, nome, sorted(msgs, key=lambda m: m["quando"]))
    g = ev.grupo(*GRUPO)
    if g:
        conversas += 1
        por_pessoa: dict[str, list[dict]] = {}
        for m in ev.mensagens(g["id"], desde):
            if not m["de_mim"]:
                por_pessoa.setdefault(m["fone"] or m["nome"] or "?", []).append(m)
        for quem, msgs in por_pessoa.items():
            fone = quem if quem.isdigit() else ""
            nome = next((n for p, n in remetentes.items() if fone and mesmo_fone(p, fone)), "") or msgs[0]["nome"]
            novas += despesas_da_conversa(fone, nome, msgs, origem="grupo")
    vistos, unicas = set(), []
    for d in novas:                     # a mesma mensagem não entra duas vezes
        if d["wamid"] not in vistos:
            vistos.add(d["wamid"])
            unicas.append(d)
    return unicas, conversas, bool(g)


EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic",
       "application/pdf": ".pdf"}


def baixar(ev: Evolution, foto: dict, destino_sem_ext: Path) -> Path:
    dados, mime = ev.baixar(foto["wamid"])
    ext = EXT.get((mime or foto.get("mime") or "").split(";")[0].strip().lower(),
                  ".jpg" if foto.get("tipo") == "image" else ".bin")
    destino = destino_sem_ext.with_name(destino_sem_ext.name + ext)
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(dados)
    return destino


def carregar(dia: str) -> dict:
    f = PASTA / f"{dia}.json"
    if f.exists():
        try:
            return json.loads(f.read_text())
        except json.JSONDecodeError:
            pass
    return {"dia": dia, "despesas": []}


def brl(v) -> str:
    return "—" if v is None else "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--horas", type=float, default=26, help="olhar mensagens das últimas N horas (padrão 26)")
    ap.add_argument("--fotos", type=Path, default=PASTA / "fotos", help="pasta das fotos (fora do git)")
    ap.add_argument("--sem-baixar", action="store_true", help="não baixa as fotos")
    ap.add_argument("--sem-gravar", action="store_true", help="não grava o JSON")
    ap.add_argument("--whatsapp", action="store_true",
                    help="manda o resumo para WHATSAPP_EMERSON (só se houver despesa nova ou foto não baixada)")
    ap.add_argument("--drive", default="", help="link da pasta do Drive, citado no resumo")
    ap.add_argument("--agora", help="simula o horário (AAAA-MM-DDTHH:MM, fuso America/Bahia)")
    a = ap.parse_args()

    remetentes = ler_remetentes(os.environ.get("DESPESAS_REMETENTES", ""))
    if not remetentes:
        print("Falta DESPESAS_REMETENTES", file=sys.stderr)
        return 2

    agora = datetime.fromisoformat(a.agora).replace(tzinfo=TZ) if a.agora else datetime.now(TZ)
    desde = agora - timedelta(hours=a.horas)
    try:
        ev = Evolution()
        novas, conversas, tem_grupo = coletar(ev, remetentes, desde)
    except AlivError as e:
        print(f"Tili Despesas — erro ao ler o WhatsApp (Evolution): {e}")
        return 1

    falhas = 0
    novas_n = 0
    por_dia: dict[str, dict] = {}
    for d in sorted(novas, key=lambda x: x["_dt"]):
        doc = por_dia.setdefault(d["data"], carregar(d["data"]))
        velha = next((x for x in doc["despesas"] if x["wamid"] == d["wamid"]), None)
        alvo = velha or d
        if velha:   # mantém o que já foi baixado; acrescenta fotos novas da janela
            conhecidas = {f["wamid"] for f in velha["fotos"]}
            velha["fotos"] += [f for f in d["fotos"] if f["wamid"] not in conhecidas]
        else:
            doc["despesas"].append(d)
            novas_n += 1
        for i, f in enumerate(alvo["fotos"], 1):
            if f.get("arquivo") or a.sem_baixar:
                continue
            nome_arq = f"{d['data']}_{d['hora'].replace(':', '')}_{slug(d['remetente'])}_{str(d['wamid'])[-6:]}_{i}"
            try:
                salvo = baixar(ev, f, a.fotos / d["data"] / nome_arq)
                f["arquivo"] = f"{d['data']}/{salvo.name}"
                f.pop("erro", None)
            except Exception as e:  # noqa: BLE001
                f["erro"] = str(e)[:120]
                falhas += 1

    for doc in por_dia.values():
        for x in doc["despesas"]:
            x.pop("_dt", None)
            x.pop("_phone", None)
        doc["total"] = round(sum(x["valor"] or 0 for x in doc["despesas"]), 2)
        doc["atualizado"] = agora.isoformat(timespec="minutes")
        if not a.sem_gravar:
            PASTA.mkdir(parents=True, exist_ok=True)
            (PASTA / f"{doc['dia']}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1))

    # ---- relatório (1ª linha = assunto)
    todas = [x for doc in por_dia.values() for x in doc["despesas"]]
    total = sum(x["valor"] or 0 for x in todas)
    L = [f"*Tili Despesas — {agora:%d/%m %H:%M}* — {novas_n} nova(s) · {len(todas)} despesa(s) / {brl(total)}"]
    for x in sorted(todas, key=lambda x: (x["data"], x["hora"])):
        fotos = len(x["fotos"])
        ok = sum(1 for f in x["fotos"] if f.get("arquivo"))
        marca = "ENTRADA · " if x.get("tipo") == "entrada" else ""
        L.append(f"- {x['data'][8:]}/{x['data'][5:7]} {x['hora']} · {x['remetente']} · {marca}{brl(x['valor'])} · "
                 f"{x['descricao'] or '(sem descrição)'} · fotos {ok}/{fotos}")
    sem_foto = sum(1 for x in todas if not x["fotos"])
    sem_valor = sum(1 for x in todas if x["valor"] is None and x.get("tipo") != "entrada")
    if sem_foto:
        L.append(f"ℹ️ {sem_foto} despesa(s) só em texto (sem foto).")
    if sem_valor:
        L.append(f"⚠️ {sem_valor} despesa(s) sem valor na legenda.")
    if falhas:
        L.append(f"⚠️ {falhas} foto(s) não baixada(s). Tento de novo na próxima rodada.")
    if a.drive:
        L.append(f"Fotos: {a.drive}")
    print("\n".join(L))
    if not tem_grupo:
        L.append('⚠️ Não achei o grupo "Tili — Despesas" no 3203: li só as conversas privadas.')
    print(f"Conversas lidas: {conversas} (autorizados: {len(remetentes)}; grupo: {'sim' if tem_grupo else 'NÃO ACHEI'}) "
          f"· janela: últimas {a.horas:g}h")
    novidade = novas_n > 0 or falhas > 0
    if not novidade:
        print("SEM NOVIDADE")
    if a.whatsapp and novidade:
        fone = re.sub(r"\D", "", os.environ.get("WHATSAPP_EMERSON", ""))
        if not fone:
            print("WhatsApp não enviado: falta WHATSAPP_EMERSON")
            return 4
        try:
            Aliv("-", "-").enviar_whatsapp(fone, "\n".join(L))
            print("WhatsApp enviado.")
        except AlivError as e:
            print(f"WhatsApp não enviado: {e}")
            return 4
    return 3 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
