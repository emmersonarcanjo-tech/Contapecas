#!/usr/bin/env python3
"""Alerta de limite de consumo dos funcionários — Tili Pizzaria (ALIV loja 150) e Tili Sushi (loja 155).

Sushi (Emerson, 05/12/2026): mesma lógica, com ALIV_USER_SUSHI/ALIV_PASS_SUSHI. O consumo das duas
lojas é somado por funcionário (mesmo nome = mesma pessoa); quem só aparece no Sushi sai com
"· Sushi" no nome. Sem as variáveis do Sushi, ou se o ALIV do Sushi falhar, segue só com a
Pizzaria e avisa no texto. O WhatsApp sai sempre pelo login da Pizzaria.

Regra do Emerson (26/10/2026): R$ 200,00 por funcionário por CICLO.
Ciclo = dia 26 de um mês até dia 25 do mês seguinte (zera no dia 26).
  - "perto"    = consumo do ciclo >= R$ 160,00
  - "estourou" = consumo do ciclo >= R$ 200,00
Consumo = lançamentos CONSUMO na carteira do funcionário
        + pedidos pagos como "Fiado / Carteira" no nome do funcionário
          (sem contar de novo o pedido que já virou CONSUMO na carteira).
Fora da conta: motoboys (driver) e donos (owner).

Só leitura no ALIV. Com --whatsapp manda UMA mensagem para WHATSAPP_EMERSON e
WHATSAPP_ADMIN pelo WhatsApp da loja, e só se alguém estiver perto ou estourado.
Sem --whatsapp só imprime (dry-run). Rodando de madrugada (antes das 08:00),
considera a noite anterior como "hoje" — assim a rodada das 02:20 do dia 26
ainda fecha o ciclo que terminou no dia 25.

Com --fechamento: relatório do ciclo que FECHOU (26 a 25), com todos os
funcionários que consumiram, em texto + PDF. Com --whatsapp manda os dois para
WHATSAPP_EMERSON e WHATSAPP_ADMIN (Rotina do dia 26).

Com --descontar-folha (a partir do ciclo 26/11–25/12/2026): fecha a lista do que cada
funcionário tem de consumo para descontar na folha. O ALIV já faz o desconto sozinho: o
consumo fica como dívida na Carteira da Equipe e o saldo do dia 5 (folha_clt.py) abate essa
dívida do líquido. Por isso esta opção NÃO lança um segundo desconto (seria cobrar duas
vezes): ela confere a carteira de cada um, separa o que a folha desconta do que fica de fora
(fiado no nome do funcionário, quem não é registrado) e, com --confirmar, grava a lista em
monitor/consumo/descontos/AAAA-MM.json e (com --whatsapp) manda para o Emerson e o
administrativo. Sem --confirmar é teste: só mostra, não grava e não envia nada.

Códigos de saída: 0 ok · 1 erro no ALIV · 2 faltam ALIV_USER/ALIV_PASS · 3 WhatsApp falhou
· 4 ciclo anterior ao desconto em folha.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import unicodedata
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from monitor import TZ, Aliv, AlivError, brl, num

LIMITE = 200.0
AVISO = 160.0
FONES = ("WHATSAPP_EMERSON", "WHATSAPP_ADMIN")
# Desconto em folha (Emerson, 05/12/2026): vale a partir do ciclo que fecha em 25/12/2026.
# Os ciclos anteriores já foram acertados (baixa de 15/11 e folha paga em 05/12).
PRIMEIRO_CICLO_FOLHA = date(2026, 12, 25)
DIR_DESCONTOS = Path(__file__).resolve().parent / "consumo" / "descontos"
RE_FIADO = re.compile(r"Fiado[^:]*:\s*([\d.,]+)", re.I)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def valor_br(s: str) -> float:
    s = s.strip(".,")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def ciclo(hoje: date) -> tuple[date, date]:
    if hoje.day >= 26:
        ini = date(hoje.year, hoje.month, 26)
    else:
        a, m = (hoje.year, hoje.month - 1) if hoje.month > 1 else (hoje.year - 1, 12)
        ini = date(a, m, 26)
    a, m = (ini.year, ini.month + 1) if ini.month < 12 else (ini.year + 1, 1)
    return ini, date(a, m, 25)


def calcular(api: Aliv, hoje: date) -> dict:
    ini, fim = ciclo(hoje)
    INI, HOJE = ini.isoformat(), hoje.isoformat()

    func, vistos = [], set()
    for comp in dict.fromkeys((hoje.strftime("%Y-%m"), ini.strftime("%Y-%m"))):  # inclui quem saiu no ciclo
        folha = api.get("/admin/api/finance/payroll/list", {"competence": comp})
        for r in folha.get("rows", []):
            if r.get("role") not in ("driver", "owner") and r["id"] not in vistos:
                vistos.add(r["id"]); func.append(r)

    total, ja_na_carteira = {}, set()
    for f in func:
        a = api.get(f"/admin/api/finance/driver/{f['id']}/history-audit", {"start": INI, "end": HOJE})
        c = 0.0
        for x in a.get("history", []):
            if x.get("type") != "CONSUMO":
                continue
            c += abs(float(x.get("value") or 0))
            if x.get("related_order_id"):
                ja_na_carteira.add(str(x["related_order_id"]))
        total[f["id"]] = {"nome": f.get("name", "?"), "carteira": c, "fiado": 0.0,
                          "registrado": bool(f.get("is_registered") and f.get("clt")),
                          "saldo": num(f["saldo"]) if f.get("saldo") is not None else None}

    pedidos, page, more = [], 1, True
    while more and page < 60:
        r = api.get("/admin/api/orders/audit", {"start_date": INI, "end_date": HOJE,
                                                "platform": "all", "page": page})
        pedidos += r.get("orders", [])
        more, page = bool(r.get("has_more")), page + 1

    nomes = [(f["id"], norm(f.get("name"))) for f in func]
    for o in pedidos:
        if re.search(r"CANCEL", str(o.get("status") or ""), re.I):
            continue
        if str(o.get("id")) in ja_na_carteira:
            continue
        m = RE_FIADO.search(str(o.get("payment") or ""))
        if not m:
            continue
        cli = norm(o.get("customer"))
        for fid, nf in nomes:
            if cli == nf or (" " not in cli and cli == nf.split(" ")[0]):
                total[fid]["fiado"] += valor_br(m.group(1))
                break

    lista = sorted(({**t, "soma": round(t["carteira"] + t["fiado"], 2)} for t in total.values()),
                   key=lambda t: -t["soma"])
    return {"ini": ini, "fim": fim, "todos": lista,
            "estourou": [t for t in lista if t["soma"] >= LIMITE],
            "perto": [t for t in lista if AVISO <= t["soma"] < LIMITE]}


def juntar(pizzaria: dict, sushi: dict) -> dict:
    """Soma o consumo das duas lojas por funcionário (mesmo nome normalizado = mesma pessoa)."""
    por = {}
    for t in pizzaria["todos"]:
        por[norm(t["nome"])] = dict(t)
    for t in sushi["todos"]:
        k = norm(t["nome"])
        if k not in por:
            por[k] = {**t, "nome": f"{t['nome']} · Sushi"}
            continue
        a = por[k]
        a["carteira"] += t["carteira"]
        a["fiado"] += t["fiado"]
        a["soma"] = round(a["carteira"] + a["fiado"], 2)
        a["registrado"] = a.get("registrado") or t.get("registrado")
        if t.get("saldo") is not None:
            a["saldo"] = (a.get("saldo") or 0.0) + t["saldo"]
    lista = sorted(por.values(), key=lambda t: -t["soma"])
    return {**pizzaria, "todos": lista,
            "estourou": [t for t in lista if t["soma"] >= LIMITE],
            "perto": [t for t in lista if AVISO <= t["soma"] < LIMITE]}


def mensagem(r: dict, hoje: date) -> str | None:
    if not (r["estourou"] or r["perto"]):
        return None
    d = lambda x: x.strftime("%d/%m")
    linhas = [f"⚠️ Limite de consumo (R$ {LIMITE:.0f} de {d(r['ini'])} a {d(r['fim'])}) — {d(hoje)}"]
    linhas += [f"• {t['nome']} — {brl(t['soma'])} (estourou)" for t in r["estourou"]]
    linhas += [f"• {t['nome']} — {brl(t['soma'])} (perto)" for t in r["perto"]]
    linhas.append("Caixa: não lançar mais consumo para quem estourou neste ciclo.")
    return "\n".join(linhas + [r["aviso"]] * bool(r.get("aviso")))


def fim_do_ultimo_ciclo(hoje: date) -> date:
    """Dia 25 do ciclo que já fechou: dia 25 deste mês (a partir do dia 26) ou do mês passado."""
    if hoje.day >= 26:
        return date(hoje.year, hoje.month, 25)
    primeiro = hoje.replace(day=1) - timedelta(days=1)
    return date(primeiro.year, primeiro.month, 25)


def texto_fechamento(r: dict) -> str:
    d = lambda x: x.strftime("%d/%m")
    usaram = [t for t in r["todos"] if t["soma"] > 0]
    linhas = [f"📊 Fechamento de consumo dos funcionários — ciclo {d(r['ini'])} a {d(r['fim'])}",
              f"Total: {brl(sum(t['soma'] for t in usaram))} · limite {brl(LIMITE)} por funcionário"]
    if r["estourou"]:
        linhas.append(f"Estouraram ({len(r['estourou'])}):")
        linhas += [f"• {t['nome']} — {brl(t['soma'])}" for t in r["estourou"]]
    else:
        linhas.append("Ninguém estourou o limite.")
    if r["perto"]:
        linhas.append("Perto do limite: " + ", ".join(f"{t['nome']} ({brl(t['soma'])})" for t in r["perto"]))
    prox = r["fim"] + timedelta(days=1)
    linhas.append(f"Novo ciclo: {d(prox)} a 25/{(prox.replace(day=28) + timedelta(days=4)).strftime('%m')}.")
    return "\n".join(linhas + [r["aviso"]] * bool(r.get("aviso")))


def pdf_fechamento(r: dict, destino: Path) -> Path:
    import base64
    from diaristas import html_para_pdf
    logo = Path(__file__).resolve().parent / "assets" / "logo_tili.png"
    img = f'<img src="data:image/png;base64,{base64.b64encode(logo.read_bytes()).decode()}">' if logo.exists() else ""
    usaram = [t for t in r["todos"] if t["soma"] > 0]
    def sit(v):
        return ("<span class='tag est'>ESTOUROU</span>" if v >= LIMITE else
                "<span class='tag per'>PERTO</span>" if v >= AVISO else "<span class='tag ok'>OK</span>")
    linhas = "".join(f"<tr><td>{t['nome']}</td><td class=n>{brl(t['soma'])}</td>"
                     f"<td class=n>{brl(t['soma'] - LIMITE) if t['soma'] > LIMITE else '—'}</td><td>{sit(t['soma'])}</td></tr>"
                     for t in usaram) or "<tr><td colspan=4>Ninguém consumiu no ciclo.</td></tr>"
    exc = sum(t["soma"] - LIMITE for t in r["estourou"])
    d = lambda x: x.strftime("%d/%m/%Y")
    html = f"""<!doctype html><html><head><meta charset=utf-8><style>
@page{{size:A4;margin:14mm}} body{{font-family:Arial,sans-serif;color:#222;font-size:12px}}
.top{{display:flex;align-items:center;gap:14px;border-bottom:4px solid #C8102E;padding-bottom:8px}} .top img{{height:58px}}
h1{{margin:0;color:#C8102E;font-size:20px}} .sub{{color:#666}}
.cards{{display:flex;gap:10px;margin:14px 0}} .card{{flex:1;border:1px solid #F2B705;background:#fffbea;border-radius:6px;padding:8px 10px}}
.card b{{display:block;font-size:20px;color:#C8102E}}
h2{{color:#fff;background:#C8102E;padding:5px 8px;font-size:13px;margin:14px 0 6px;border-left:6px solid #F2B705}}
table{{width:100%;border-collapse:collapse}} th{{background:#F2B705;text-align:left;padding:6px}} td{{padding:6px;border-bottom:1px solid #ddd}}
.n{{text-align:right}} .tag{{padding:2px 8px;border-radius:10px;color:#fff;font-weight:bold;font-size:10.5px}}
.est{{background:#C8102E}} .per{{background:#e08a00}} .ok{{background:#2e8b57}}
.box{{border:1px solid #F2B705;background:#fffbea;padding:8px 10px;margin-top:12px;line-height:1.5}}
</style></head><body>
<div class=top>{img}<div><h1>Fechamento de consumo dos funcionários</h1>
<div class=sub>Tili Pizzaria e Sushi · ciclo {d(r['ini'])} a {d(r['fim'])} · limite {brl(LIMITE)} por funcionário</div></div></div>
<div class=cards><div class=card>Consumo total do ciclo<b>{brl(sum(t['soma'] for t in usaram))}</b></div>
<div class=card>Funcionários que consumiram<b>{len(usaram)}</b></div><div class=card>Estouraram o limite<b>{len(r['estourou'])}</b></div></div>
<h2>Consumo por funcionário</h2>
<table><tr><th>Funcionário</th><th class=n>Consumo no ciclo</th><th class=n>Acima do limite</th><th>Situação</th></tr>{linhas}</table>
<div class=box><b>Como foi calculado:</b> consumo lançado na conta do funcionário + pedidos pagos em "Fiado / Carteira"
no nome dele, no ciclo, nas duas lojas. Motoboys e donos ficam de fora.{"<br>" + r["aviso"] if r.get("aviso") else ""}<br><b>Excedente total:</b> {brl(exc)} acima do limite, somando quem estourou.</div>
</body></html>"""
    return html_para_pdf(html, destino)


def plano_desconto(r: dict) -> dict:
    """Separa o consumo do ciclo em: o que a folha desconta, o que já saiu e o que fica de fora.

    Na folha do ALIV o líquido do registrado é salário + carteira − vales: a dívida de consumo
    que está na carteira sai sozinha no saldo do dia 5. Então:
      - na_folha  = consumo do ciclo ainda em aberto na carteira (limitado à dívida atual);
      - ja_saiu   = consumo do ciclo que uma folha anterior (ou um acerto) já quitou;
      - fora      = o que a folha não enxerga: fiado no nome dele, ou quem não é registrado.
    """
    itens = []
    for t in r["todos"]:
        if t["soma"] <= 0.009:
            continue
        cart, fiado = round(t["carteira"], 2), round(t["fiado"], 2)
        divida = cart if t.get("saldo") is None else round(max(0.0, -t["saldo"]), 2)
        aberto = min(cart, divida)
        if t.get("registrado"):
            na_folha, ja_saiu, fora = aberto, round(cart - aberto, 2), fiado
            motivo = "fiado no nome dele (não está na carteira)" if fiado > 0.009 else ""
        else:
            na_folha, ja_saiu, fora = 0.0, round(cart - aberto, 2), round(aberto + fiado, 2)
            motivo = "não está na folha CLT" if fora > 0.009 else ""
        itens.append({"nome": t["nome"], "consumo_ciclo": t["soma"], "na_folha": round(na_folha, 2),
                      "ja_descontado": ja_saiu, "fora_da_folha": round(fora, 2), "motivo": motivo})
    fim = r["fim"]
    a, m = (fim.year, fim.month + 1) if fim.month < 12 else (fim.year + 1, 1)
    return {"ini": r["ini"], "fim": fim, "desconto_em": date(a, m, 5), "itens": itens, "aviso": r.get("aviso", ""),
            "total_folha": round(sum(i["na_folha"] for i in itens), 2),
            "total_fora": round(sum(i["fora_da_folha"] for i in itens), 2)}


def texto_desconto(p: dict, teste: bool) -> str:
    d = lambda x: x.strftime("%d/%m")
    linhas = [f"🧾 Consumo → desconto na folha — ciclo {d(p['ini'])} a {d(p['fim'])}"
              + (" — TESTE, nada gravado" if teste else ""),
              f"Desconta no saldo do dia {d(p['desconto_em'])}: {brl(p['total_folha'])} "
              "(o ALIV abate sozinho da carteira; não é lançado de novo)"]
    for i in p["itens"]:
        if i["na_folha"] > 0.009:
            extra = f" · {brl(i['ja_descontado'])} já saiu em folha anterior" if i["ja_descontado"] > 0.009 else ""
            linhas.append(f"• {i['nome']} — {brl(i['na_folha'])}{extra}")
    fora = [i for i in p["itens"] if i["fora_da_folha"] > 0.009]
    if fora:
        linhas.append(f"Fora da folha — acertar à mão ({brl(p['total_fora'])}):")
        linhas += [f"• {i['nome']} — {brl(i['fora_da_folha'])} ({i['motivo']})" for i in fora]
    so_ja = [i for i in p["itens"] if i["na_folha"] <= 0.009 and i["fora_da_folha"] <= 0.009]
    if so_ja:
        linhas.append("Já descontado antes: " + ", ".join(f"{i['nome']} ({brl(i['ja_descontado'])})" for i in so_ja))
    if not p["itens"]:
        linhas.append("Ninguém consumiu no ciclo.")
    return "\n".join(linhas + [p["aviso"]] * bool(p.get("aviso")))


def descontar_folha(api: Aliv, r: dict, confirmar: bool, whatsapp: bool) -> int:
    if r["fim"] < PRIMEIRO_CICLO_FOLHA:
        print(f"\nDesconto em folha: só a partir do ciclo que fecha em {PRIMEIRO_CICLO_FOLHA:%d/%m/%Y}. "
              f"O ciclo {r['ini']:%d/%m} a {r['fim']:%d/%m} já foi acertado — nada feito.")
        return 4
    p = plano_desconto(r)
    arq = DIR_DESCONTOS / f"{p['fim']:%Y-%m}.json"
    print("\n" + texto_desconto(p, teste=not confirmar))
    if not confirmar:
        print(f"\n(teste: não gravei {arq.name} nem enviei WhatsApp — use --confirmar)")
        return 0
    if arq.exists():
        print(f"\nJá registrado antes em {arq.name} — não gravei nem enviei de novo.")
        return 0
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text(json.dumps({"ciclo": [p["ini"].isoformat(), p["fim"].isoformat()],
                               "desconto_em": p["desconto_em"].isoformat(),
                               "total_na_folha": p["total_folha"], "total_fora_da_folha": p["total_fora"],
                               "funcionarios": p["itens"]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Gravado: {arq}")
    if whatsapp and enviar(api, texto_desconto(p, teste=False)):
        return 3
    return 0


def enviar(api: Aliv, texto: str, pdf: Path | None = None, legenda: str = "") -> int:
    falhas = 0
    for var in FONES:
        fone = re.sub(r"\D", "", os.environ.get(var, ""))
        if not fone:
            print(f"WHATSAPP {var}: variável não definida", file=sys.stderr)
            falhas += 1
            continue
        try:
            api.enviar_whatsapp(fone, texto)
            if pdf is not None:
                api.enviar_whatsapp(fone, legenda, arquivo=pdf)
            print(f"WHATSAPP {var}: enviado.", file=sys.stderr)
        except (AlivError, OSError) as e:
            print(f"WHATSAPP {var}: falhou — {e}", file=sys.stderr)
            falhas += 1
    return falhas


def main() -> int:
    ap = argparse.ArgumentParser(description="Alerta de limite de consumo dos funcionários (ALIV, só leitura)")
    ap.add_argument("--hoje", help="simula a data (AAAA-MM-DD)")
    ap.add_argument("--whatsapp", action="store_true", help="envia o alerta (sem isso, só mostra)")
    ap.add_argument("--fechamento", action="store_true", help="relatório (texto + PDF) do ciclo que fechou no dia 25")
    ap.add_argument("--pdf", metavar="ARQ.pdf", help="onde salvar o PDF do fechamento")
    ap.add_argument("--descontar-folha", action="store_true",
                    help="lista do consumo do ciclo fechado para o desconto na folha (teste, sem --confirmar)")
    ap.add_argument("--confirmar", action="store_true",
                    help="com --descontar-folha: grava a lista (e envia, com --whatsapp)")
    a = ap.parse_args()

    user, pwd = os.environ.get("ALIV_USER"), os.environ.get("ALIV_PASS")
    if not user or not pwd:
        print("ERRO: faltam ALIV_USER/ALIV_PASS.", file=sys.stderr)
        return 2
    if a.hoje:
        hoje = date.fromisoformat(a.hoje)
    else:  # madrugada (antes das 08:00) ainda conta como a noite anterior
        hoje = (datetime.now(TZ) - timedelta(hours=8)).date()
    if a.fechamento or a.descontar_folha:
        hoje = fim_do_ultimo_ciclo(hoje if a.hoje else datetime.now(TZ).date())
    api = Aliv(user, pwd)
    try:
        r = calcular(api, hoje)
    except (AlivError, OSError) as e:
        print(f"ERRO ALIV: {e}", file=sys.stderr)
        return 1
    aviso = ""
    us, ps = os.environ.get("ALIV_USER_SUSHI"), os.environ.get("ALIV_PASS_SUSHI")
    if us and ps:
        try:
            r = juntar(r, calcular(Aliv(us, ps), hoje))
        except (AlivError, OSError) as e:
            aviso = f"⚠️ Sushi não entrou na conta (ALIV do Sushi falhou: {str(e)[:80]})."
    else:
        aviso = "⚠️ Sushi não entrou na conta (faltam ALIV_USER_SUSHI/ALIV_PASS_SUSHI)."
    if aviso:
        print(aviso, file=sys.stderr)
    r["aviso"] = aviso

    print(f"Ciclo {r['ini']:%d/%m} a {r['fim']:%d/%m} — {len(r['todos'])} funcionários")
    for t in r["todos"]:
        if t["soma"] > 0:
            print(f"  {t['nome']}: {brl(t['soma'])} (carteira {brl(t['carteira'])} + fiado {brl(t['fiado'])})")
    if a.fechamento:
        texto = texto_fechamento(r)
        print("\n" + texto)
        destino = Path(a.pdf) if a.pdf else Path(tempfile_dir()) / f"Consumo_funcionarios_{r['ini']:%d-%m}_a_{r['fim']:%d-%m}.pdf"
        try:
            pdf = pdf_fechamento(r, destino)
            print(f"PDF: {pdf}")
        except Exception as e:  # sem PDF ainda manda o texto
            print(f"PDF não gerado: {e}", file=sys.stderr)
            pdf = None
        rc = 0
        if not a.whatsapp:
            print("\n(dry-run: WhatsApp não enviado)")
        elif enviar(api, texto, pdf, f"Fechamento de consumo {r['ini']:%d/%m} a {r['fim']:%d/%m}") or pdf is None:
            rc = 3
        if a.descontar_folha:
            rc = max(rc, descontar_folha(api, r, a.confirmar, a.whatsapp))
        return rc
    if a.descontar_folha:
        return descontar_folha(api, r, a.confirmar, a.whatsapp)

    msg = mensagem(r, hoje)
    if not msg:
        print("Ninguém perto do limite — nada enviado.")
        return 0
    print("\n" + msg)
    if not a.whatsapp:
        print("\n(dry-run: WhatsApp não enviado)")
        return 0

    return 3 if enviar(api, msg) else 0


def tempfile_dir() -> str:
    import tempfile
    return tempfile.gettempdir()


if __name__ == "__main__":
    sys.exit(main())
