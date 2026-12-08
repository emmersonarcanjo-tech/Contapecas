#!/usr/bin/env python3
"""Motoboys contratados novos: lê o que o administrativo manda no WhatsApp e atualiza o cadastro no ALIV.

Pedido do Emerson (08/12/2026): a Daiane (administrativo, número de WHATSAPP_ADMIN) manda para o número
dos relatórios (3203) os dados de cada motoboy contratado novo, assim:

    Dados para cadastro : -07/12/2026
    NOME COMPLETO
    MOTOBOY CONTRATADO
    Começando hoje 07/12/2026
    CNPJ - PIX : 00.000.000/0001-00

junto com os PDFs (cartão CNPJ e certificado de MEI). Para cada bloco "MOTOBOY CONTRATADO" o script:
  1. confere o CNPJ (dígitos verificadores) e procura um PDF da mesma conversa com esse CNPJ e o nome;
  2. acha o motoboy no ALIV pelo nome (usuário com cargo de entregador, na Pizzaria);
  3. com --confirmar, põe "CNPJ <número>" no nome do cadastro (é isso que faz o motoboy sair do relatório
     diário dos diaristas e entrar no relatório semanal dos contratados, prestadores.py), grava o CPF do
     certificado de MEI e a data de início, sem mexer em mais nada do cadastro.
Não cria usuário novo (o ALIV exige senha, e senha quem define é a loja): se o motoboy ainda não tem
cadastro, avisa o Emerson. Sem documento que confirme, ou com mais de um cadastro parecido, não altera.

CPF e CNPJ ficam só no ALIV: não entram em mensagem, log, arquivo nem commit. Só leitura no WhatsApp
(nunca responde ao administrativo). O resumo vai para o Emerson pelo 3203 (--whatsapp) só quando há novidade.

Uso: motoboys_novos.py [--dias 7] [--confirmar] [--whatsapp]
Saída: 0 ok · 1 erro (ALIV ou Evolution) · 2 faltam variáveis · 3 WhatsApp falhou.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import TZ, Aliv, AlivError  # noqa: E402
from evolution_ler import Evolution  # noqa: E402
from diaristas import normaliza  # noqa: E402

RE_CNPJ = re.compile(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}")
RE_CPF = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
RE_DATA = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


def cnpj_valido(d: str) -> bool:
    if len(d) != 14 or d == d[0] * 14:
        return False
    for n in (12, 13):
        pesos = list(range(n - 7, 1, -1)) + list(range(9, 1, -1))
        r = sum(int(a) * b for a, b in zip(d[:n], pesos)) % 11
        if int(d[n]) != (0 if r < 2 else 11 - r):
            return False
    return True


def fmt_cnpj(d: str) -> str:
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def blocos(msgs: list[dict]) -> list[dict]:
    """Cada mensagem "Dados para cadastro" de motoboy contratado → {nome, cnpj, inicio}."""
    out = []
    for m in msgs:
        t = m.get("texto") or ""
        if m.get("de_mim") or "dados para cadastro" not in normaliza(t) or "contratado" not in normaliza(t):
            continue
        linhas = [l.strip(" *_") for l in t.splitlines() if l.strip(" *_")]
        nome = next((l for l in linhas[1:] if not re.search(r"\d", l) and "contratado" not in normaliza(l)), "")
        c = RE_CNPJ.search(t)
        cnpj = re.sub(r"\D", "", c.group(0)) if c else ""
        datas = RE_DATA.findall(t)
        ini = f"{datas[-1][2]}-{datas[-1][1]}-{datas[-1][0]}" if datas else ""
        out.append({"nome": re.sub(r"\s+", " ", nome).strip(), "cnpj": cnpj, "inicio": ini, "quando": m["quando"]})
    return out


def textos_dos_pdfs(ev: Evolution, msgs: list[dict]) -> list[str]:
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, m in enumerate(msgs):
            if m.get("de_mim") or m.get("tipo") != "document" or "pdf" not in (m.get("mime") or ""):
                continue
            try:
                dados, _ = ev.baixar(m["id"])
                f = Path(tmp) / f"{n}.pdf"
                f.write_bytes(dados)
                out.append(subprocess.run(["pdftotext", "-layout", str(f), "-"], capture_output=True, text=True,
                                          timeout=60).stdout)
            except (AlivError, OSError, subprocess.SubprocessError):
                continue
    return out


def documento(cnpj: str, nome: str, pdfs: list[str]) -> tuple[bool, str]:
    """(há PDF com este CNPJ e este nome?, CPF do certificado de MEI ou "")."""
    achou, cpf = False, ""
    alvo = normaliza(nome)
    for t in pdfs:
        if cnpj not in {re.sub(r"\D", "", c) for c in RE_CNPJ.findall(t)} or alvo not in normaliza(t):
            continue
        achou = True
        if "microempreendedor individual" in normaliza(t) and not cpf:
            c = RE_CPF.search(t)
            cpf = c.group(0) if c else ""
    return achou, cpf


def candidatos(usuarios: list[dict], nome: str) -> list[dict]:
    """Entregadores cujo nome (sem o CNPJ) está contido no nome completo enviado, ou o contrário."""
    alvo = set(normaliza(nome).split())
    out = []
    for u in usuarios:
        if u.get("role") != "driver" or not u.get("is_active"):
            continue
        base = set(normaliza(re.split(r"(?i)\bCNPJ\b", u.get("full_name") or "")[0]).split())
        if len(base) >= 2 and (base <= alvo or alvo <= base):
            out.append(u)
    return out


def salvar(api: Aliv, u: dict, nome: str, cpf: str, inicio: str) -> bool:
    """Regrava o cadastro com os mesmos dados, trocando só nome, CPF e data de início."""
    from rateio import _form
    campos = {"user_id": str(u["id"]), "full_name": nome, "email": u.get("email") or "", "phone": u.get("phone") or "",
              "password": "", "role": u["role"], "store_id": str(u["store_id"]),
              "salary_amount": str(u.get("salary_amount") or 0), "salary_frequency": u.get("salary_frequency") or "mensal",
              "cpf": cpf or u.get("cpf") or "", "hired_at": u.get("hired_at") or inicio or "", "pis": u.get("pis") or "",
              "tip_share_percent": str(u.get("tip_share_percent") or 0),
              "service_commission_percent": "" if u.get("service_commission_percent") is None else str(u["service_commission_percent"]),
              "permissions_json": json.dumps(u.get("permissions") or []),
              "login_schedule_json": json.dumps(u.get("login_schedule") or []),
              "sem_taxa_entrega_str": "on" if u.get("sem_taxa_entrega") else "off"}
    for chave, campo in (("is_active", "is_active_str"), ("is_registered", "is_registered_str"),
                         ("receive_stock_alerts", "receive_stock_alerts_str")):
        if u.get(chave):
            campos[campo] = "on"
    st, d = _form(api, "/admin/users/save", campos)
    return st == 200 and not (isinstance(d, dict) and d.get("success") is False)


def main() -> int:
    ap = argparse.ArgumentParser(description="Motoboys contratados novos (WhatsApp do administrativo → ALIV)")
    ap.add_argument("--dias", type=int, default=7, help="quantos dias de mensagens olhar (padrão 7)")
    ap.add_argument("--confirmar", action="store_true", help="grava no ALIV (sem isso só mostra)")
    ap.add_argument("--whatsapp", action="store_true", help="manda o resumo ao Emerson quando há novidade")
    a = ap.parse_args()
    falta = [v for v in ("ALIV_USER", "ALIV_PASS", "WHATSAPP_ADMIN") if not os.environ.get(v)]
    if falta:
        print("ERRO: defina " + ", ".join(falta))
        return 2
    agora = datetime.now(TZ)
    try:
        ev = Evolution()
        msgs = []
        for jid in ev.enderecos(os.environ["WHATSAPP_ADMIN"]):
            msgs += ev.mensagens(jid, agora - timedelta(days=a.dias))
        msgs.sort(key=lambda m: m["quando"])
        pedidos = blocos(msgs)
        pdfs = textos_dos_pdfs(ev, msgs) if pedidos else []
        api = Aliv(os.environ["ALIV_USER"], os.environ["ALIV_PASS"])
        api.login()
        usuarios = (api.get("/admin/api/users/data") or {}).get("users") or [] if pedidos else []
    except (AlivError, OSError) as e:
        print(f"Tili — Motoboys novos — ERRO\n\n{e}")
        return 1

    feitos, conferir, ja = [], [], []
    for p in pedidos:
        nome = p["nome"].title()
        if not cnpj_valido(p["cnpj"]):
            conferir.append(f"{nome}: CNPJ da mensagem não confere (dígito errado ou faltando)")
            continue
        tem_doc, cpf = documento(p["cnpj"], p["nome"], pdfs)
        cs = candidatos(usuarios, p["nome"])
        com_este = [u for u in cs if p["cnpj"] in re.sub(r"\D", "", u.get("full_name") or "")]
        if com_este:
            ja.append(nome)
            continue
        if not cs:
            conferir.append(f"{nome}: ainda não tem cadastro de entregador no ALIV — criar o usuário (com senha) e me avisar")
            continue
        if len(cs) > 1:
            conferir.append(f"{nome}: há {len(cs)} cadastros parecidos no ALIV — não alterei")
            continue
        u = cs[0]
        if "CNPJ" in (u.get("full_name") or "").upper():
            conferir.append(f"{nome}: o cadastro do ALIV já tem outro CNPJ no nome — não alterei")
            continue
        if not tem_doc:
            conferir.append(f"{nome}: não achei PDF com o nome e o CNPJ dele na conversa — não alterei")
            continue
        novo = f"{u['full_name'].strip()} CNPJ {fmt_cnpj(p['cnpj'])}"
        if not a.confirmar:
            feitos.append(f"{nome} (simulação: passaria a contratado desde {p['inicio'] or '?'})")
            continue
        try:
            ok = salvar(api, u, novo, cpf, p["inicio"])
        except (AlivError, OSError) as e:
            ok = False
            conferir.append(f"{nome}: erro ao gravar no ALIV ({str(e)[:80]})")
            continue
        if ok:
            feitos.append(f"{nome}: agora é contratado no ALIV (início {p['inicio'][8:]}/{p['inicio'][5:7]})" if p["inicio"]
                          else f"{nome}: agora é contratado no ALIV")
        else:
            conferir.append(f"{nome}: o ALIV recusou a alteração")

    linhas = [f"🛵 *Tili — Motoboys contratados novos* ({agora:%d/%m})"]
    if feitos:
        linhas += ["", "*Cadastrados:*"] + [f"• {x}" for x in feitos]
        linhas += ["Entram no relatório semanal dos contratados e saem do relatório diário dos diaristas.",
                   "Se algum trabalhou como diarista nesta mesma semana, conferir para não pagar o dia duas vezes."]
    if conferir:
        linhas += ["", "*Para conferir:*"] + [f"• {x}" for x in conferir]
    if not feitos and not conferir:
        linhas.append(f"Nada novo: {len(pedidos)} pedido(s) na conversa, {len(ja)} já cadastrado(s).")
    texto = "\n".join(linhas)
    print(texto)
    if a.whatsapp and (feitos or conferir):
        try:
            Aliv("-", "-").enviar_whatsapp(re.sub(r"\D", "", os.environ.get("WHATSAPP_EMERSON", "")), texto)
            print("WHATSAPP: enviado.", file=sys.stderr)
        except (AlivError, OSError) as e:
            print(f"WHATSAPP: {e}", file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
