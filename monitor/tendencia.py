"""Tendência de faturamento do mês para o Monitor da Operação — só leitura no ALIV.

Pedido do Emerson (15/12/2026): mostrar no relatório de acompanhamento de vendas, para as lojas
somadas e por loja (Pizzaria e Sushi):
  1. acumulado do mês até agora × o mesmo período do mês passado (mesmos dias, mesma hora);
  2. projeção de fechamento (ESTIMATIVA): acumulado + média dos mesmos dias da semana das últimas
     4 semanas para os dias que faltam, sem contar as folgas coletivas (24/12) nem as segundas do
     Sushi (fechado), comparada com o total do mês passado;
  3. ritmo: quanto precisa vender por dia, nos dias que faltam, para empatar com o mês passado.

Faturamento contado como no relatório: pedidos do turno (16h–04h), sem cancelados nem Pix pendente.
Os dias fechados ficam guardados em monitor/snapshots/vendas_dias.json (só data e valor por loja),
para a rodada seguinte não reler o mês inteiro; a Rotina já faz o commit dessa pasta.
A tendência nunca derruba o relatório: qualquer falha vira None.
"""
from __future__ import annotations

import json
import os
import sys
from calendar import monthrange
from datetime import date, datetime, timedelta

from monitor import (SNAP_DIR, TZ, Aliv, AlivError, brl, janela_turno, lista_pedidos, num, parse_dt,
                     pct, status_de)

CACHE = SNAP_DIR / "vendas_dias.json"
FOLGAS = {date(2026, 12, 24)}        # folga coletiva: ninguém vende
SUSHI_FECHADO = {0}                  # dias da semana em que o Sushi não abre (0 = segunda)
SEMANAS = 4
LOJAS = (("piz", "Pizzaria"), ("sushi", "Sushi"))
MESES = ("", "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
         "outubro", "novembro", "dezembro")


def aberto(loja: str, d: date) -> bool:
    return d not in FOLGAS and not (loja == "sushi" and d.weekday() in SUSHI_FECHADO)


def _pedidos(api: Aliv, ini: date, fim: date) -> list[dict]:
    """Lista (sem detalhe) dos pedidos criados de `ini` a `fim`, dias civis."""
    out, page = {}, 1
    while page < 400:
        lote = lista_pedidos(api.get("/admin/api/orders/audit",
                                     {"start_date": ini.isoformat(), "end_date": fim.isoformat(),
                                      "page": page, "limit": 200}))
        if not lote:
            break
        for o in lote:
            if isinstance(o, dict) and o.get("id") is not None:
                out.setdefault(o["id"], o)
        page += 1
    return list(out.values())


def _valido(o: dict) -> bool:
    st = status_de(o)
    return not st.startswith("CANCELADO") and st != "AGUARDANDO_PAGAMENTO"


def vendas_por_turno(api: Aliv, ini: date, fim: date, ate: datetime | None = None) -> dict[date, float]:
    """{dia do turno: vendas} para os turnos de `ini` a `fim` (cada turno = 16h do dia às 04h do seguinte).
    Com `ate`, só conta pedidos criados até esse momento."""
    out = {ini + timedelta(days=k): 0.0 for k in range((fim - ini).days + 1)}
    for o in _pedidos(api, ini, fim + timedelta(days=1)):
        if not _valido(o):
            continue
        criado = parse_dt(o.get("created_at"), ini.year)
        if criado is None or (ate is not None and criado > ate):
            continue
        for d in (criado.date(), criado.date() - timedelta(days=1)):
            if d in out:
                a, b = janela_turno(d)
                if a <= criado < b:
                    out[d] += num(o.get("total"))
    return {d: round(v, 2) for d, v in out.items()}


def _ler_cache() -> dict:
    try:
        c = json.loads(CACHE.read_text(encoding="utf-8"))
        return c if isinstance(c, dict) else {}
    except (OSError, ValueError):
        return {}


def dias_fechados(api: Aliv, loja: str, ini: date, fim: date, gravar: bool) -> dict[date, float]:
    """Vendas dos turnos fechados de `ini` a `fim`, lendo do ALIV só o que falta no arquivo."""
    cache = _ler_cache()
    meu = cache.setdefault(loja, {})
    falta = [ini + timedelta(days=k) for k in range((fim - ini).days + 1)
             if (ini + timedelta(days=k)).isoformat() not in meu]
    if falta:
        # em pedaços de até 10 dias, para a lista do ALIV não ficar longa demais
        bloco = [falta[0]]
        blocos = [bloco]
        for d in falta[1:]:
            if (d - bloco[-1]).days == 1 and len(bloco) < 10:
                bloco.append(d)
            else:
                bloco = [d]
                blocos.append(bloco)
        for b in blocos:
            for d, v in vendas_por_turno(api, b[0], b[-1]).items():
                meu[d.isoformat()] = v
        if gravar:
            corte = (fim - timedelta(days=100)).isoformat()
            for l in list(cache):
                if isinstance(cache[l], dict):
                    cache[l] = {k: v for k, v in sorted(cache[l].items()) if k >= corte}
            SNAP_DIR.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=0, sort_keys=True) + "\n", encoding="utf-8")
    return {date.fromisoformat(k): float(v) for k, v in meu.items() if ini.isoformat() <= k <= fim.isoformat()}


def calcular_loja(loja: str, dia: date, hoje_parcial: float, fechados: dict[date, float],
                  ref_hoje: float | None) -> dict:
    """Contas de uma loja. `fechados` = vendas dos turnos fechados (mês passado inteiro até ontem);
    `ref_hoje` = vendas do mesmo dia do mês passado até a mesma hora (None se o dia não existe lá)."""
    ini_mes = dia.replace(day=1)
    fim_mes = dia.replace(day=monthrange(dia.year, dia.month)[1])
    fim_ant = ini_mes - timedelta(days=1)
    ini_ant = fim_ant.replace(day=1)
    acum_fechado = sum(v for d, v in fechados.items() if ini_mes <= d < dia)
    acum = acum_fechado + hoje_parcial
    ult_ref = min(dia.day - 1, fim_ant.day)
    ref = sum(v for d, v in fechados.items() if ini_ant <= d <= ini_ant.replace(day=ult_ref)) if ult_ref else 0.0
    ref += ref_hoje or 0.0
    total_ant = sum(v for d, v in fechados.items() if ini_ant <= d <= fim_ant)

    def media(wd: int) -> float:
        vals, d = [], dia - timedelta(days=1)
        while len(vals) < SEMANAS and (dia - d).days <= 70:
            if d.weekday() == wd and aberto(loja, d) and fechados.get(d, 0) > 0:
                vals.append(fechados[d])
            d -= timedelta(days=1)
        return sum(vals) / len(vals) if vals else 0.0

    restantes = [dia + timedelta(days=k) for k in range(1, (fim_mes - dia).days + 1)
                 if aberto(loja, dia + timedelta(days=k))]
    hoje_proj = max(hoje_parcial, media(dia.weekday())) if aberto(loja, dia) else hoje_parcial
    proj = acum_fechado + hoje_proj + sum(media(d.weekday()) for d in restantes)
    return {"loja": loja, "acum": acum, "ref": ref, "total_ant": total_ant, "proj": proj,
            "restantes": len(restantes), "falta": total_ant - acum,
            "ritmo": (total_ant - acum) / len(restantes) if restantes else None}


def coletar(api_piz: Aliv, dia: date, agora: datetime, piz_hoje: float, sushi_hoje: float | None,
            gravar: bool = True) -> dict | None:
    """Tendência do mês do turno `dia`. None se algo falhar (o relatório segue sem ela)."""
    try:
        ini_mes = dia.replace(day=1)
        fim_ant = ini_mes - timedelta(days=1)
        ini_ant = fim_ant.replace(day=1)
        ontem = dia - timedelta(days=1)
        ref_dia = ini_ant.replace(day=dia.day) if dia.day <= fim_ant.day else None
        ref_ate = agora - (dia - ref_dia) if ref_dia else None
        apis = {"piz": api_piz}
        us, pw = os.environ.get("ALIV_USER_SUSHI"), os.environ.get("ALIV_PASS_SUSHI")
        if sushi_hoje is not None and us and pw:
            apis["sushi"] = Aliv(us, pw)
            apis["sushi"].login()
        lojas = {}
        for loja, api in apis.items():
            fechados = dias_fechados(api, loja, ini_ant, ontem, gravar)
            ref_hoje = vendas_por_turno(api, ref_dia, ref_dia, ref_ate)[ref_dia] if ref_dia else None
            lojas[loja] = calcular_loja(loja, dia, piz_hoje if loja == "piz" else float(sushi_hoje or 0),
                                        fechados, ref_hoje)
        tot = {k: sum(x[k] for x in lojas.values()) for k in ("acum", "ref", "total_ant", "proj", "falta")}
        tot["restantes"] = lojas["piz"]["restantes"]
        tot["ritmo"] = tot["falta"] / tot["restantes"] if tot["restantes"] else None
        fim_mes = dia.replace(day=monthrange(dia.year, dia.month)[1])
        return {"dia": dia, "mes": MESES[dia.month], "mes_ant": MESES[fim_ant.month], "fim_mes": fim_mes,
                "ref_ate": ref_dia, "total": tot, "lojas": lojas, "so_pizzaria": "sushi" not in lojas}
    except (AlivError, OSError, KeyError, ValueError, TypeError) as e:
        print(f"aviso: tendência do mês indisponível: {e}", file=sys.stderr)
        return None


def _var(a: float, b: float) -> str:
    if not b:
        return "—"
    v = (a - b) / b
    return f"{'+' if v >= 0 else '−'}{pct(abs(v))}"


def linhas(t: dict) -> list[tuple[str, dict]]:
    """[(nome, contas)] na ordem: lojas somadas, Pizzaria, Sushi."""
    out = [] if t["so_pizzaria"] else [("Total", t["total"])]
    return out + [(nome, t["lojas"][k]) for k, nome in LOJAS if k in t["lojas"]]


def ritmo_txt(x: dict, t: dict) -> str:
    if x["falta"] <= 0:
        return f"já passou {t['mes_ant']} em {brl(-x['falta'])}"
    if not x["restantes"]:
        return f"faltam {brl(x['falta'])} e não há mais dias no mês"
    return f"{brl(x['ritmo'])} por dia nos {x['restantes']} dias que faltam (a partir de amanhã)"


def texto(t: dict | None) -> list[str]:
    if not t:
        return ["TENDÊNCIA DO MÊS", "• indisponível nesta rodada"]
    d = t["dia"]
    L = [f"TENDÊNCIA DO MÊS — {t['mes']} × {t['mes_ant']} (turnos 16h–04h, sem cancelados)"]
    for nome, x in linhas(t):
        L.append(f"• {nome} — acumulado 01 a {d:%d/%m}: {brl(x['acum'])} vs {brl(x['ref'])} nos mesmos dias de "
                 f"{t['mes_ant']} ({_var(x['acum'], x['ref'])})")
        L.append(f"  projeção de fechamento (estimativa): {brl(x['proj'])} vs {brl(x['total_ant'])} de "
                 f"{t['mes_ant']} ({_var(x['proj'], x['total_ant'])})")
        L.append(f"  para empatar com {t['mes_ant']}: {ritmo_txt(x, t)}")
    L.append("• Projeção = acumulado + média dos mesmos dias da semana das últimas 4 semanas; fora 24/12 (folga) "
             "e as segundas do Sushi. É estimativa.")
    return L
