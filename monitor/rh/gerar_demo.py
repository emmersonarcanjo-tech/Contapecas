#!/usr/bin/env python3
"""RH Tili — gera a página de DEMONSTRAÇÃO do módulo de adiantamento (pedido do Emerson, 09/12/2026).

Só leitura no ALIV (lojas 150 e 155): nome, cargo, admissão e salário dos colaboradores registrados.
Nada é enviado a funcionário, nada é lançado na folha e nada muda no ALIV. CPF, PIS, telefone e
e-mail não entram na página. Regras do Emerson (09/12/2026): o vale do dia 20 é automático para todos
(40% do salário, de uma vez só, sem pedido); é o único adiantamento; desconto no saldo do dia 5. Gerentes: 40% só do salário base.

Uso: python3 monitor/rh/gerar_demo.py [saida.html]   (a saída tem salários: não vai para o repositório)
"""
import json, sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import notas_entrada as ne  # noqa: E402

AQUI = Path(__file__).resolve().parent


def curto(nome: str) -> str:
    p = [x for x in str(nome).split() if "cnpj" not in x.lower() and not any(c.isdigit() for c in x)]
    out = []
    for x in p:  # primeiro nome + próximo sobrenome, pulando "de", "da", "dos"...
        out.append(x)
        if len([y for y in out if y.lower() not in ("de", "da", "do", "dos", "das", "e")]) >= 2:
            break
    return " ".join(w.lower() if w.lower() in ("de", "da", "do", "dos", "das", "e") else w.title() for w in out)


def coletar(hoje: date) -> dict:
    colab, adm, pend = [], [], 0
    for loja in ("Pizzaria", "Sushi"):
        for u in ne.Loja(loja).api.get("/admin/api/users/data").get("users") or []:
            sal = float(u.get("salary_amount") or 0)
            if not u.get("is_active", True) or u.get("role") == "driver" or u.get("is_owner"):
                continue
            if not u.get("is_registered") or sal <= 0:
                continue
            incompleto = not (u.get("cpf") and u.get("pis") and u.get("hired_at"))
            pend += incompleto
            c = {"nome": curto(u.get("full_name")), "cargo": str(u.get("role_label") or "").title(), "loja": loja, "sal": sal, "adm": str(u.get("hired_at") or "")[:10],
                 # gerente: o vale é 40% só do salário base (sem os 40% de gerência), como na folha_clt.py
                 "base": round(sal / 1.40, 2) if u.get("role") == "manager" else sal}
            colab.append(c)
            h = c["adm"]
            if h and h >= (hoje - timedelta(days=90)).isoformat():
                adm.append({**c, "data": h, "pend": incompleto})
    colab.sort(key=lambda c: c["nome"])
    adm.sort(key=lambda a: a["data"], reverse=True)
    return {"gerado": hoje.isoformat(), "colab": colab, "adm": adm, "pend": pend}


def main() -> None:
    saida = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("rh_tili_demo.html")
    d = coletar(date.today())
    saida.write_text((AQUI / "demo.html").read_text().replace("__DADOS__", json.dumps(d, ensure_ascii=False)))
    print(f"RH Tili (demonstração): {len(d['colab'])} colaboradores, {len(d['adm'])} admissões em 90 dias, "
          f"{d['pend']} cadastros com pendência → {saida}")


if __name__ == "__main__":
    main()
