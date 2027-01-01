#!/usr/bin/env python3
"""Taxas de entrega do ALIV (taxa cobrada do cliente, por bairro) — Pizzaria (150) e Sushi (155).

Pedido do Emerson (01/01/2027): deixar pronto o passo que troca a taxa do cliente para um valor único
(R$ 15,00) em todos os bairros, guardando antes a lista atual para poder voltar.

  python3 monitor/taxas_entrega.py ler                       # só leitura: grava monitor/taxas/<loja>_AAAA-MM-DD.json
  python3 monitor/taxas_entrega.py trocar --valor 15         # SIMULA (não grava) nas duas lojas
  python3 monitor/taxas_entrega.py trocar --valor 15 --loja Pizzaria --confirmar
  python3 monitor/taxas_entrega.py voltar --arquivo monitor/taxas/pizzaria_2027-01-01.json --confirmar

Regras: só muda o campo `fee` (taxa do cliente). O valor do motoboy (`driver_fee`) é reenviado igual ao
que está e conferido depois; se o 1º bairro gravado voltar diferente do esperado (motoboy, visível no app,
frete grátis, id), PARA na hora. Bairro com taxa 0 e bairro "de exceção" (fora do app) só entram com
--incluir-zero / --incluir-excecao. Não grava nada sem --confirmar. Nunca roda sozinho: não há Rotina.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from monitor import Aliv, AlivError, BASE_URL, TZ
from notas_entrada import LOJAS, Loja

PASTA = Path(__file__).resolve().parent / "taxas"
CAMPOS = ("id", "neighborhood", "fee", "driver_fee", "driver_fee_canais", "free_shipping_min", "show_in_app",
          "outros_nomes", "outro_nome_de", "repetido_de")


def ler(api: Aliv) -> list[dict]:
    r = api.get("/admin/api/fees/list")
    lista = r if isinstance(r, list) else (r.get("fees") or [])
    return [{k: x.get(k) for k in CAMPOS} for x in lista]


def operacional(api: Aliv, loja_id: int) -> dict:
    out: dict = {}

    def anda(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("min_order_value", "pedido_minimo_retirada", "uma_taxa_por_endereco",
                         "driver_fee_override_active", "accept_delivery"):
                    out[k] = v
                else:
                    anda(v)
    anda(api.get(f"/admin/api/stores/{loja_id}/operational-config"))
    return out


def gravar(api: Aliv, bairro: str, taxa: float, motoboy) -> tuple[int, object]:
    campos = {"neighborhood": bairro, "fee": f"{taxa:.2f}"}
    if motoboy is not None:
        campos["driver_fee"] = str(motoboy)
    b = uuid.uuid4().hex
    corpo = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in campos.items())
    req = urllib.request.Request(BASE_URL + "/admin/api/fees/save", data=(corpo + f"--{b}--\r\n").encode(),
                                 method="POST", headers={"Content-Type": f"multipart/form-data; boundary={b}",
                                                         "Accept": "application/json"})
    return api._send(req)


def aplicar(L: Loja, alvo: dict[int, float], confirmar: bool) -> int:
    """alvo: id do bairro → taxa nova. Devolve quantos mudaram (ou mudariam)."""
    antes = {x["id"]: x for x in ler(L.api)}
    fazer = [(antes[i], v) for i, v in alvo.items() if i in antes and abs(float(antes[i]["fee"] or 0) - v) > 0.004]
    print(f"{L.nome}: {len(antes)} bairros, {len(fazer)} a mudar" + ("" if confirmar else " (SIMULAÇÃO, nada gravado)"))
    if not confirmar or not fazer:
        return len(fazer)
    copia = PASTA / f"{L.nome.lower()}_antes_{datetime.now(TZ):%Y-%m-%d_%H%M}.json"
    PASTA.mkdir(exist_ok=True)
    copia.write_text(json.dumps(list(antes.values()), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  cópia de antes: {copia}")
    feitos = 0
    for n, (x, v) in enumerate(fazer):
        st, d = gravar(L.api, x["neighborhood"], v, x["driver_fee"])
        if st != 200 or (isinstance(d, dict) and d.get("success") is False):
            raise AlivError(f"{L.nome}: não gravei {x['neighborhood']} (HTTP {st}: {str(d)[:150]})")
        feitos += 1
        if n == 0:                                   # confere o 1º antes de seguir
            time.sleep(1)
            agora = {y["id"]: y for y in ler(L.api)}
            y = agora.get(x["id"])
            igual = y and all(y[k] == x[k] for k in CAMPOS if k != "fee") and abs(float(y["fee"]) - v) < 0.005
            if not igual or len(agora) != len(antes):
                raise AlivError(f"{L.nome}: o 1º bairro ({x['neighborhood']}) não ficou como esperado — parei. "
                                f"Antes {x} · agora {y} · bairros {len(antes)}→{len(agora)}")
        time.sleep(0.4)
    depois = {y["id"]: y for y in ler(L.api)}
    erros = [antes[i]["neighborhood"] for i, v in alvo.items()
             if i in antes and (i not in depois or abs(float(depois[i]["fee"] or 0) - v) > 0.004)]
    moto = [antes[i]["neighborhood"] for i in antes if i in depois and depois[i]["driver_fee"] != antes[i]["driver_fee"]]
    print(f"  gravados {feitos} · releitura: {len(erros)} com taxa diferente do pedido · "
          f"{len(moto)} com valor do motoboy alterado · bairros {len(antes)}→{len(depois)}")
    if erros or moto or len(antes) != len(depois):
        raise AlivError(f"{L.nome}: releitura não bateu — taxa {erros[:8]} · motoboy {moto[:8]}")
    return feitos


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ler")
    t = sub.add_parser("trocar")
    t.add_argument("--valor", type=float, required=True)
    t.add_argument("--incluir-zero", action="store_true", help="também muda bairro com taxa 0,00")
    t.add_argument("--incluir-excecao", action="store_true", help="também muda bairro fora do app (exceção)")
    t.add_argument("--so-abaixo", action="store_true", help="só muda bairro com taxa MENOR que o valor (não baixa os mais caros)")
    v = sub.add_parser("voltar")
    v.add_argument("--arquivo", required=True)
    for p in (t, v):
        p.add_argument("--loja", choices=list(LOJAS))
        p.add_argument("--confirmar", action="store_true")
    a = ap.parse_args()
    try:
        if a.cmd == "ler":
            PASTA.mkdir(exist_ok=True)
            for nome in LOJAS:
                L = Loja(nome)
                dados = {"loja": nome, "lido_em": datetime.now(TZ).isoformat(timespec="minutes"),
                         "operacional": operacional(L.api, L.api.loja_esperada), "bairros": ler(L.api)}
                arq = PASTA / f"{nome.lower()}_{datetime.now(TZ):%Y-%m-%d}.json"
                arq.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"{nome}: {len(dados['bairros'])} bairros → {arq}")
        elif a.cmd == "trocar":
            for nome in ([a.loja] if a.loja else list(LOJAS)):
                L = Loja(nome)
                bairros = sorted(ler(L.api), key=lambda x: not x["show_in_app"])      # primeiro os do app
                alvo = {x["id"]: a.valor for x in bairros
                        if (a.incluir_zero or float(x["fee"] or 0) > 0) and (a.incluir_excecao or x["show_in_app"])
                        and not (a.so_abaixo and float(x["fee"] or 0) >= a.valor)}
                aplicar(L, alvo, a.confirmar)
        else:
            dados = json.loads(Path(a.arquivo).read_text(encoding="utf-8"))
            nome = a.loja or dados["loja"]
            if nome != dados.get("loja", nome):
                raise AlivError("o arquivo é de outra loja")
            aplicar(Loja(nome), {x["id"]: float(x["fee"] or 0) for x in dados["bairros"]}, a.confirmar)
    except AlivError as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
