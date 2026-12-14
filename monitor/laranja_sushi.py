#!/usr/bin/env python3
"""Laranja do Sushi: baixa no estoque da Pizzaria a laranja dos sucos vendidos no Sushi.

Pedido do Emerson (14/12/2026): as caixas de laranja ficam num estoque só (Pizzaria, loja 150),
mas o Sushi (loja 155) também vende suco e a ficha de lá não consegue baixar insumo de outra loja.
Todo dia a Rotina lê os sucos de laranja vendidos no Sushi no dia anterior (todos os canais,
avulsos e dentro de combos) e lança na Pizzaria UMA saída do insumo Laranja:
300 ml = 1/35 de caixa, 500 ml = 1/24, 1 L = 1/12. Motivo: "consumo do Sushi DD/MM".

- Não duplica: antes de lançar, procura nos movimentos da Laranja uma saída com o mesmo motivo.
- Recupera dias perdidos: confere os últimos --dias dias (padrão 4), nunca antes de 14/12/2026
  (dia da contagem física que acertou o saldo).
- Não altera fichas nem outros insumos. Sem WhatsApp quando dá certo; com --whatsapp, avisa o
  Emerson pelo 3203 só se falhar.

Uso: laranja_sushi.py [--dia AAAA-MM-DD] [--dias 4] [--confirmar] [--whatsapp]
Sem --confirmar só mostra a conta. Saída: 0 ok, 1 erro.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import TZ, Aliv, AlivError  # noqa: E402
from notas_entrada import Loja  # noqa: E402

INICIO = date(2026, 12, 14)
INSUMO = "Laranja"
FRACAO = {"300ml": 1 / 35, "500ml": 1 / 24, "1l": 1 / 12}


def n(s) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", str(s or "")) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s.lower()).strip()


def tamanho(nome: str) -> str | None:
    """Tamanho do suco de laranja pelo nome do produto; None se não for suco de laranja."""
    x = n(nome)
    if "suco" not in x or "laranja" not in x:
        return None
    if re.search(r"\b300\s*ml", x):
        return "300ml"
    if re.search(r"\b500\s*ml", x):
        return "500ml"
    if re.search(r"\b1\s*(l|lt|lts|litro)\b|\b1000\s*ml", x):
        return "1l"
    return "?"


def sucos_do_dia(sushi: Loja, dia: date) -> tuple[dict, list[str]]:
    rel = sushi.api.get("/admin/api/reports/products", {"start": dia.isoformat(), "end": dia.isoformat()})
    qtd = {k: 0.0 for k in FRACAO}
    estranhos = []

    def soma(nome, q):
        t = tamanho(nome)
        if t in qtd:
            qtd[t] += q
        elif t == "?":
            estranhos.append(f"{nome} ({q:g})")

    for x in rel.get("report_data", []):
        q = float(x.get("qty") or 0)
        comps = x.get("compositions") or []
        if comps:  # combo: conta os sucos que saíram dentro dele
            for c in comps:
                for l in c.get("lines") or []:
                    soma(l.get("name"), float(c.get("qty") or 0) * float(l.get("qty") or 1))
        else:
            soma(x.get("name"), q)
    return qtd, estranhos


def motivos_lancados(pizzaria: Loja, desde: date) -> set[str]:
    """Motivos das saídas manuais de Laranja já lançadas de `desde` para cá (para não duplicar)."""
    achados, cursor = set(), None
    for _ in range(60):
        p = {"limit": "100", "search_term": INSUMO, "search_order": "", "category_id": "all",
             "movement_type": "all", "location_id": "all"}
        if cursor:
            p["cursor"] = cursor
        r = pizzaria.api.get("/admin/inventory/transactions", p)
        for t in r.get("data", []):
            if t.get("item") == INSUMO and str(t.get("type")).upper() == "OUT":
                achados.add(n(t.get("reason")))
        cursor = r.get("next_cursor")
        if not r.get("has_more") or not cursor or cursor[:10] < desde.isoformat():
            return achados
    raise AlivError("não consegui conferir os movimentos da Laranja (lista longa demais); nada foi lançado")


def main() -> int:
    ap = argparse.ArgumentParser(description="Baixa na Pizzaria a laranja dos sucos vendidos no Sushi.")
    ap.add_argument("--dia", help="um dia só (AAAA-MM-DD); padrão: os últimos --dias dias até ontem")
    ap.add_argument("--dias", type=int, default=4)
    ap.add_argument("--confirmar", action="store_true", help="lança no ALIV (sem isso, só mostra)")
    ap.add_argument("--whatsapp", action="store_true", help="avisa o Emerson pelo 3203 se falhar")
    a = ap.parse_args()
    feitos = []
    try:
        ontem = datetime.now(TZ).date() - timedelta(days=1)
        dias = [date.fromisoformat(a.dia)] if a.dia else [ontem - timedelta(days=k) for k in range(a.dias - 1, -1, -1)]
        dias = [d for d in dias if INICIO <= d <= ontem] if not a.dia else dias
        if not dias:
            print("Nada a fazer: nenhum dia fechado desde a contagem de 14/12/2026.")
            return 0
        sushi, pizzaria = Loja("Sushi"), Loja("Pizzaria")
        ings = pizzaria.api.get("/admin/inventory/api/ingredients")
        ings = ings.get("ingredients", []) if isinstance(ings, dict) else ings
        lar = [i for i in ings if i.get("name") == INSUMO and i.get("unit") == "CX"]
        if len(lar) != 1:
            raise AlivError(f"insumo {INSUMO} em caixa não encontrado na Pizzaria ({len(lar)} achados)")
        lancados = motivos_lancados(pizzaria, min(dias))
        for d in dias:
            motivo = f"consumo do Sushi {d:%d/%m}"
            qtd, estranhos = sucos_do_dia(sushi, d)
            if estranhos:
                raise AlivError(f"{d:%d/%m}: suco de laranja sem tamanho reconhecido: " + "; ".join(estranhos))
            caixas = round(sum(qtd[k] * FRACAO[k] for k in FRACAO), 4)
            linha = (f"{d:%d/%m}: 300 ml {qtd['300ml']:g}, 500 ml {qtd['500ml']:g}, 1 L {qtd['1l']:g} "
                     f"→ {caixas:.3f} caixa(s)".replace(".", ","))
            if caixas <= 0:
                print(linha + " — sem suco, nada a lançar")
                continue
            if n(motivo) in lancados:
                print(linha + " — já lançado")
                continue
            if not a.confirmar:
                print(linha + " — a lançar (use --confirmar)")
                continue
            st, r = pizzaria.post_json("/admin/inventory/transaction", {
                "ingredient_id": lar[0]["id"], "type": "out", "quantity": caixas, "reason": motivo, "preview": False,
                "manager_identifier": os.environ["ALIV_USER"], "manager_password": os.environ["ALIV_PASS"]})
            if st != 200 or not (isinstance(r, dict) and r.get("success")):
                msg = r.get("message") or r.get("code") if isinstance(r, dict) else ""
                raise AlivError(f"{d:%d/%m}: o ALIV não aceitou a saída (HTTP {st} {msg})")
            feitos.append(linha)
            print(linha + f" — lançado; saldo {float(r.get('new_stock') or 0):.2f} cx".replace(".", ","))
    except (AlivError, KeyError, ValueError, OSError) as e:
        print(f"ERRO: {e}", file=sys.stderr)
        if a.whatsapp:
            try:
                Aliv("-", "-").enviar_whatsapp(
                    os.environ["WHATSAPP_EMERSON"],
                    "Tili — Laranja do Sushi: a baixa de hoje NÃO foi feita.\n" + str(e)[:400]
                    + ("\nJá lançado nesta execução: " + "; ".join(feitos) if feitos else ""))
            except (AlivError, KeyError) as e2:
                print(f"ERRO no aviso: {e2}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
