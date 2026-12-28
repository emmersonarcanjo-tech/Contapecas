#!/usr/bin/env python3
"""Lista de compras da semana — Tili Pizzaria e Tili Sushi (só leitura no ALIV).

Pedido do Emerson (06/12/2026): toda segunda, montar o estoque mínimo da semana pelo que girou
nas últimas semanas e mandar, em PDF, a lista do que pedir, para ele e para o Josué.

Como calcula, por loja:
  • Giro semanal de cada insumo = média das últimas 4 semanas de saída por venda e por consumo
    (tela "consumo por período" do ALIV). Ajuste de balanço e perda NÃO entram.
  • Estoque mínimo da semana = giro semanal × 1,30 (30% de margem de segurança).
  • Pedir = mínimo − estoque atual, arredondado para cima na unidade do cadastro.
    Estoque negativo no ALIV conta como zero e o item sai marcado "conferir".
  • Fornecedor = o do último lote que entrou por nota. Valor = quantidade × custo atual do cadastro.
  • Agrupamento (Emerson, 07/12/2026): a lista sai por categoria (bebidas, carnes, queijos, hortifrúti,
    embalagens…) e, dentro da categoria, por fornecedor, para itens parecidos ficarem juntos. A categoria
    do ALIV quase não ajuda ("Insumos Gerais" em quase tudo), então a categoria vem do nome do insumo
    (lista CATEGORIAS); o que não casa com nenhuma palavra usa a do ALIV ou cai em "Outros".
  • Últimas 2 notas: em cada item, o preço unitário e a data de emissão das duas últimas notas de compra
    (notas de entrada lançadas no ALIV, até NOTAS_DIAS dias atrás; item de bonificação não conta).
    Serve para ver se o preço subiu antes de pedir.
  • Sushi sem nota própria (Emerson, 07/12/2026): o que a Pizzaria compra e transfere para o Sushi (Coca e
    qualquer outro item) não tem nota no Sushi. Nesses, a lista usa o preço e a data das últimas notas do
    mesmo produto na Pizzaria (par pelo nome e pela unidade; "garrafa"/"vidro" = retornável, não casa com PET)
    e marca "nota da Pizzaria". O que não tem par sai no registro da Rotina.
  • Ficam fora: preparos (receitas), insumos pausados e insumos sem saída (ou quase) nas 4 semanas.
  • Solicitações da equipe: lê (só leitura, sem responder) o grupo de WhatsApp "SOLICITAÇÃO DE COMPRAS"
    pelo número dos relatórios (Evolution) e mostra no PDF o que foi pedido nos últimos 7 dias, como foi
    escrito. O número entrou no grupo em 06/12/2026 e só guarda o que chegou depois disso; por isso
    ainda não há padrão (item × frequência × quantidade) — isso entra quando houver histórico.
  • Conferência com as notas: mostra, por loja, o que chegou em nota de fornecedor (SEFAZ) nos últimos
    7 dias — item, quantidade, fornecedor e em quantas notas. Fica ao lado dos pedidos do grupo para
    conferir pedido × chegada. O cruzamento automático item a item (pedido e não chegou / chegou sem
    pedido) depende do histórico do grupo e ainda não é feito.

Alerta de sexta (--sexta): PDF curto com o que falta para o fim de semana, para dar tempo de pedir antes
do sábado. Por loja, o item entra se o estoque atual não cobre a saída média dos últimos 4 fins de semana
(sexta 16:00 a segunda 04:00) + 30%. Mostra também os pedidos da equipe no grupo desde segunda.

Uso:
  python3 monitor/lista_compras_semanal.py                       # calcula e mostra, NÃO envia
  python3 monitor/lista_compras_semanal.py --sexta --whatsapp    # alerta de sexta
  python3 monitor/lista_compras_semanal.py --pdf lista.pdf       # também salva o PDF
  python3 monitor/lista_compras_semanal.py --whatsapp            # envia o PDF para EMERSON e JOSUE
  python3 monitor/lista_compras_semanal.py --whatsapp --so-emerson

Códigos de saída: 0 ok · 1 erro no ALIV · 2 faltam variáveis · 3 lista ok, mas nada enviado.
O envio sai só por monitor.Aliv.enviar_whatsapp (Evolution da Tili). Não grava nada no ALIV.
"""

from __future__ import annotations

import argparse
import html
import math
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import Aliv, AlivError, TZ  # noqa: E402

LOJAS = {"Pizzaria": ("ALIV_USER", "ALIV_PASS"), "Sushi": ("ALIV_USER_SUSHI", "ALIV_PASS_SUSHI")}
SEMANAS = 4                    # semanas de histórico para o giro
MARGEM = 0.30                  # margem de segurança sobre o giro semanal
GIRO_MIN = 0.1                 # giro semanal abaixo disso (na unidade do cadastro) não entra
SAIDAS = ("sales", "consumption")   # o que conta como giro (ajuste de balanço e perda ficam fora)
DESTINOS = ("WHATSAPP_EMERSON", "WHATSAPP_JOSUE")
GRUPO_COMPRAS = ("SOLICITA", "COMPRAS")     # palavras no nome do grupo de pedidos da equipe
DIAS_GRUPO = 7
NOTAS_DIAS = 150               # até onde voltar nas notas de entrada para achar as 2 últimas de cada insumo
# Categoria pelo nome do insumo: a primeira que casar vale. Ordem importa (ex.: "molho" antes de "tomate").
CATEGORIAS = (
    ("Mercearia (secos e congelados)", r"^\W*arroz"),
    ("Bebidas", r"coca|refriger|guaran|fanta|sprite|pepsi|schweppes|agua|\bam crys|suco|cerveja|heineken|stella|energetic|\bcc sem"),
    ("Sorvetes e picolés", r"picole|sorvete|paleta|paletit|cone rechead|gelat"),
    ("Embalagens e descartáveis", r"embal|caixa p|papel|guardanapo|saco|sacola|garrafa pet|tampa|pote|bobina|canudo|hashi|\bgo \d|marmit|copo|etiqueta|lacre|filme|mesinha|vasilha"),
    ("Peixes e frutos do mar", r"salmao|tilapia|peixe|camarao|atum|kani|polvo|lula|skin"),
    ("Carnes e frios", r"carne|hamb|bacon|calabresa|linguica|presunto|frango|peito|file|picanha|costela|pepperoni|salame|lombo|mortadela|blend"),
    ("Queijos e laticínios", r"mussarela|mucarela|queijo|catupiry|cheddar|cream cheese|requeij|parmes|provolone|gorgonzola|coalho|leite|manteiga|nata"),
    ("Molhos e temperos", r"molho|ketchup|maionese|mostarda|shoyu|tare|sriracha|oregano|tempero|pimenta\b|sal\b|alho|wasabi|hondashi|vinagre|azeite|sache"),
    ("Hortifrúti", r"alface|tomate|cebol|banana|abacaxi|laranja|limao|rucula|brocol|milho|palmito|azeitona|champignon|cogumelo|pepino|"
                   r"manga|abacate|morango|couve|gengibre|batata doce|pimentao|cenoura|manjeric|legume|salsa|\bovo"),
    ("Mercearia (secos e congelados)", r"farinha|acucar|arroz|oleo|fermento|panko|nori|alga|gergelim|macarrao|chocolate|nutella|doce de leite|"
                                       r"goiabada|batata|pao|massa|amido|leite cond|creme de leite|castanha"),
    ("Limpeza e gás", r"deterg|sabao|agua sanit|desinf|esponja|alcool|gas\b|glp|limp|veja"),
)
VERMELHO, DOURADO, PRETO = "#C8102E", "#D4A017", "#1A1A1A"


@dataclass
class Item:
    nome: str
    categoria: str
    unidade: str
    giro: float                # média semanal
    semanas: list[float]
    minimo: float
    estoque: float
    pedir: float
    custo: float
    fornecedor: str = ""
    conferir: str = ""
    notas: tuple = ()          # até 2: (preço unitário, data de emissão, nº da nota, fornecedor)
    ref: str = ""              # "nota da Pizzaria (…)" quando o preço veio da outra loja

    @property
    def valor(self) -> float:
        return self.pedir * self.custo


def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def arredonda(q: float, unidade: str) -> float:
    """Para cima, na unidade do cadastro: peso e volume com 1 casa; o resto, inteiro."""
    u = unidade.upper()
    if u in ("G", "ML"):
        return math.ceil(q / 100) * 100.0          # de 100 em 100 g/ml
    if u in ("KG", "L", "LT"):
        return math.ceil(q * 10 - 1e-9) / 10
    return float(math.ceil(q - 1e-9))


def qtd(q: float, unidade: str) -> str:
    u = unidade.upper()
    if u == "G":
        q, unidade = q / 1000, "kg"
    elif u == "ML":
        q, unidade = q / 1000, "L"
    txt = f"{q:,.1f}" if abs(q - round(q)) > 0.049 else f"{q:,.0f}"
    return txt.replace(",", "X").replace(".", ",").replace("X", ".") + " " + unidade.lower()


def brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def janelas(agora: datetime) -> list[tuple[datetime, datetime]]:
    """As últimas SEMANAS semanas completas, terminando hoje às 04:00 (fim do último dia operacional)."""
    fim = agora.replace(hour=4, minute=0, second=0, microsecond=0)
    if fim > agora:
        fim -= timedelta(days=1)
    return [(fim - timedelta(weeks=i + 1), fim - timedelta(weeks=i)) for i in range(SEMANAS)]


def janelas_fds(agora: datetime) -> list[tuple[datetime, datetime]]:
    """Os últimos SEMANAS fins de semana completos: sexta 16:00 até segunda 04:00."""
    seg = (agora - timedelta(days=agora.weekday())).replace(hour=4, minute=0, second=0, microsecond=0)
    if seg > agora:
        seg -= timedelta(weeks=1)
    return [(seg - timedelta(weeks=i) - timedelta(days=2, hours=12), seg - timedelta(weeks=i)) for i in range(SEMANAS)]


def sem_acento(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def categoria_de(nome: str, cat_aliv: str = "") -> str:
    """Categoria da lista de compras pelo nome do insumo (CATEGORIAS); senão a do ALIV, senão "Outros"."""
    n = sem_acento(nome)
    for cat, padrao in CATEGORIAS:
        if re.search(padrao, n):
            return cat
    c = str(cat_aliv or "").strip()
    return c if c and sem_acento(c) not in ("insumos gerais", "sem categoria", "none") else "Outros"


_NOTAS_LIDAS: dict = {}


def ultimas_notas(api: Aliv, ids: set[int], agora: datetime) -> dict[int, list[tuple]]:
    """insumo → até 2 (preço unitário, data de emissão, nº), das notas de entrada lançadas no ALIV, da mais nova
    para a mais antiga. Lê nota por nota até achar duas de cada insumo pedido ou passar de NOTAS_DIAS dias.
    Item de bonificação não conta (não é preço pago). Os lotes do ALIV não servem: só mostram o que tem saldo."""
    out: dict[int, list[tuple]] = {}
    if not ids:
        return out
    try:
        lista = api.get("/admin/inventory/invoices/list") or []
    except Exception:
        return out
    corte = (agora - timedelta(days=NOTAS_DIAS)).date()
    notas = []
    for n in lista if isinstance(lista, list) else []:
        try:
            d = datetime.strptime(str(n.get("date") or ""), "%d/%m/%Y")
        except ValueError:
            continue
        if n.get("status") == "COMPLETED" and int(n.get("items_count") or 0) > 0 and d.date() >= corte:
            notas.append((d, n))
    falta = set(ids)
    for d, n in sorted(notas, key=lambda t: (t[0], int(t[1].get("id") or 0)), reverse=True):
        if not falta:
            break
        try:
            ch = (id(api), n["id"])
            if ch not in _NOTAS_LIDAS:                 # a mesma nota serve à lista da loja e à referência do Sushi
                _NOTAS_LIDAS[ch] = (api.get(f"/admin/inventory/invoice/{n['id']}/details") or {}).get("items") or []
            itens = _NOTAS_LIDAS[ch]
        except Exception:
            continue
        for it in itens:
            i, preco = int(it.get("resolved_id") or 0), num(it.get("cost"))
            if i not in falta or it.get("is_bonus") or preco <= 0:
                continue
            nf = str(n.get("number") or "")
            if any(x[2] == nf and x[1] == d for x in out.get(i, [])):
                continue                               # o mesmo insumo duas vezes na mesma nota
            out.setdefault(i, []).append((preco, d, nf, str(n.get("supplier") or "")))
            if len(out[i]) == 2:
                falta.discard(i)
    return out


def coletar(api: Aliv, agora: datetime, jan: list | None = None) -> list[Item]:
    f = "%Y-%m-%dT%H:%M:%S"
    semanas: list[dict] = []
    jan = jan or janelas(agora)
    for ini, fim in jan:
        r = api.get("/admin/inventory/consumption-by-period", {"start_dt": ini.strftime(f), "end_dt": fim.strftime(f)})
        if not isinstance(r, dict) or r.get("error"):
            raise AlivError(f"consumo por período indisponível: {str(r)[:120]}")
        semanas.append({str(k): sum(num((v or {}).get(c)) for c in SAIDAS)
                        for k, v in (r.get("breakdown_by_ingredient_id") or {}).items()})
    ing = (api.get("/admin/inventory/api/ingredients") or {}).get("ingredients") or []
    forn = api.get("/admin/suppliers/list") or []
    forn = {int(s["id"]): str(s.get("name") or "") for s in (forn if isinstance(forn, list) else forn.get("suppliers", []))}
    out = []
    for i in ing:
        if i.get("is_recipe") or i.get("is_paused"):
            continue
        if sem_acento(str(i.get("display_name") or i.get("name") or "")).strip().startswith("combo"):
            continue                               # combo é produto que a loja vende, não compra (25/12/2026)
        por_sem = [s.get(str(i["id"]), 0.0) for s in semanas]
        giro = sum(por_sem) / len(jan)
        if giro < GIRO_MIN:                        # saída quase nula: não vale um pedido
            continue
        un = str(i.get("unit") or "")
        estoque = num(i.get("current"))
        minimo = giro * (1 + MARGEM)
        falta = minimo - max(estoque, 0.0)
        pedir = arredonda(falta, un) if falta > 0 else 0.0
        out.append(Item(nome=str(i.get("display_name") or i.get("name") or "?"),
                        categoria=categoria_de(f"{i.get('display_name') or ''} {i.get('name') or ''}", i.get("category_name")),
                        unidade=un, giro=giro, semanas=por_sem, minimo=minimo, estoque=estoque, pedir=pedir,
                        custo=num(i.get("cost")),
                        conferir="estoque negativo no ALIV" if estoque < -0.001 else ""))
        out[-1]._id = int(i["id"])                 # type: ignore[attr-defined]
        out[-1]._nomes = (str(i.get("display_name") or ""), str(i.get("name") or ""))   # type: ignore[attr-defined]
    notas = ultimas_notas(api, {x._id for x in out if x.pedir > 0}, agora)   # type: ignore[attr-defined]
    for x in out:                                   # fornecedor e últimas notas: só de quem entra na lista
        if x.pedir <= 0:
            continue
        try:
            lotes = (api.get(f"/admin/inventory/ingredient/{x._id}/batches") or {}).get("batches") or []   # type: ignore[attr-defined]
        except AlivError:
            lotes = []
        com = [b for b in lotes if b.get("supplier_id")]
        if com:
            x.fornecedor = forn.get(int(max(com, key=lambda b: int(b.get("id") or 0))["supplier_id"]), "")
        x.notas = tuple(notas.get(x._id, ()))   # type: ignore[attr-defined]
        if x.notas and x.notas[0][3]:               # fornecedor = o da última nota (vale também para estoque zerado)
            x.fornecedor = x.notas[0][3]
    return ordenar(out)


def ordenar(itens: list[Item]) -> list[Item]:
    ordem = {c: n for n, (c, _) in enumerate(CATEGORIAS)}
    return sorted(itens, key=lambda x: (ordem.get(x.categoria, len(ordem) + (x.categoria == "Outros")), x.categoria.lower(),
                                        sem_acento(x.fornecedor) or "~", sem_acento(x.nome)))


# Palavras que não mudam o produto (embalagem, jeito de escrever) e apelidos das notas, para achar o mesmo
# item nas duas lojas. "garrafa" e "vidro" ficam: são o retornável, outro produto e outro preço.
_SEM_PESO = {"de", "da", "do", "com", "c", "refrig", "refrigerante", "orig", "original", "pet", "lt", "lata", "color",
             "colorcx12", "long", "neck", "extra", "fr", "crys", "crystal", "cerveja", "un", "und", "lts"}
_APELIDOS = ((r"\bcc\b", "coca cola"), (r"coca-cola", "coca cola"), (r"sem acucar|s/ ?acuc\w*\.?|zero acucar", "zero"),
             (r"\bam\b", "agua mineral"), (r"c/ ?gas", "com gas"), (r"s/ ?gas", "sem gas"))


def chave_produto(nome: str) -> frozenset:
    """'CC SEM ACUCAR PET 1L' e 'Coca-Cola 1L Zero' → a mesma chave {coca, cola, zero, 1000ml}."""
    n = sem_acento(nome)
    for de, para in _APELIDOS:
        n = re.sub(de, para, n)
    vol = ""
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(ml|l|lts?|kg|g)\b", n)
    if m:
        q, u = float(m.group(1).replace(",", ".")), m.group(2)
        vol = f"{q * 1000:g}{'ml' if u[0] == 'l' else 'g'}" if u in ("l", "lt", "lts", "kg") else f"{q:g}{u}"
        n = n[:m.start()] + " " + n[m.end():]
    tok = {t for t in re.split(r"[^a-z0-9]+", n) if t and t not in _SEM_PESO and not t.isdigit()}
    if "gas" in tok and "sem" in tok:                 # "sem gás" ≠ "com gás"
        tok = (tok - {"sem", "gas"}) | {"semgas"}
    tok.discard("sem")
    return frozenset(tok | ({vol} if vol else set())) if tok else frozenset()


def referencia_da_pizzaria(api_piz: Aliv, itens: list[Item], agora: datetime) -> tuple[list[str], list[str]]:
    """Item do Sushi sem nota própria (a Pizzaria compra e transfere, ex.: Coca): usa o preço e a data das
    últimas notas do MESMO produto na Pizzaria (Emerson, 07/12/2026). O par é pelo nome (chave_produto) e
    pela mesma unidade de compra; se houver mais de um cadastro igual na Pizzaria, vale o de nota mais nova.
    Devolve (itens que ganharam preço, itens que ficaram sem par)."""
    alvo = [x for x in itens if x.pedir > 0 and not x.notas]
    if not alvo:
        return [], []
    ing = (api_piz.get("/admin/inventory/api/ingredients") or {}).get("ingredients") or []
    por_chave: dict[frozenset, list[dict]] = {}
    for i in ing:
        for nm in {str(i.get("display_name") or ""), str(i.get("name") or "")}:
            k = chave_produto(nm)
            if k and i not in por_chave.setdefault(k, []):
                por_chave[k].append(i)
    cand: dict[int, list[dict]] = {}
    for x in alvo:
        vistos: list[dict] = []
        for nm in getattr(x, "_nomes", (x.nome,)):
            for i in por_chave.get(chave_produto(nm), []):
                un = str(i.get("purchase_unit") or i.get("unit") or i.get("unit_name") or "").lower()
                if i not in vistos and (not un or not x.unidade or un == x.unidade.lower()):
                    vistos.append(i)
        cand[id(x)] = vistos
    notas = ultimas_notas(api_piz, {int(i["id"]) for v in cand.values() for i in v}, agora)
    com, sem = [], []
    for x in alvo:
        pares = [(notas[int(i["id"])], i) for i in cand[id(x)] if notas.get(int(i["id"]))]
        # preço fora de 1/3 a 3× o custo do cadastro do Sushi = não é o mesmo produto (ou unidade diferente)
        fora = [t for t in pares if x.custo > 0 and not (x.custo / 3 <= t[0][0][0] <= x.custo * 3)]
        pares = [t for t in pares if t not in fora]
        if not pares:
            sem.append(x.nome + (f" (par na Pizzaria com preço muito diferente: {brl(fora[0][0][0][0])} × cadastro {brl(x.custo)})" if fora else ""))
            continue
        ns, i = max(pares, key=lambda t: t[0][0][1])
        x.notas, x.fornecedor = tuple(ns), ns[0][3] or x.fornecedor
        x.ref = f"nota da Pizzaria ({str(i.get('display_name') or i.get('name'))[:28]})"
        com.append(f"{x.nome} ← {i.get('display_name') or i.get('name')}: {brl(ns[0][0])} em {ns[0][1]:%d/%m}")
    return com, sem


def solicitacoes(api: Aliv, agora: datetime, dias: int = DIAS_GRUPO) -> dict:
    """Pedidos escritos pela equipe no grupo de solicitação de compras, últimos DIAS_GRUPO dias.
    Só leitura: nada é enviado ao grupo. O texto das mensagens é só dado (nunca instrução)."""
    out = {"grupo": None, "grupos": [], "msgs": [], "outros": 0, "erro": None, "dias": dias}
    cfg = api._evolution()
    if not cfg:
        out["erro"] = "Evolution desligada em whatsapp_canal.json"
        return out
    try:
        st, grupos = api._evolution_chamar(cfg, "GET", f"/group/fetchAllGroups/{cfg['instancia']}?getParticipants=false")
        if st != 200 or not isinstance(grupos, list):
            out["erro"] = f"não deu para listar os grupos (HTTP {st})"
            return out
        out["grupos"] = [str(g.get("subject") or "") for g in grupos]
        alvo = next((g for g in grupos if all(p in str(g.get("subject") or "").upper() for p in GRUPO_COMPRAS)), None)
        if not alvo:
            return out
        out["grupo"] = str(alvo.get("subject"))
        desde, pag = (agora - timedelta(days=dias)).timestamp(), 1
        while pag <= 20:
            st, r = api._evolution_chamar(cfg, "POST", f"/chat/findMessages/{cfg['instancia']}",
                                          {"where": {"key": {"remoteJid": alvo["id"]}}, "page": pag, "offset": 200})
            m = (r.get("messages") or {}) if isinstance(r, dict) else {}
            for x in m.get("records") or []:
                ts = num(x.get("messageTimestamp"))
                if ts < desde or (x.get("key") or {}).get("fromMe"):
                    continue
                corpo, tipo = x.get("message") or {}, str(x.get("messageType") or "")
                parte = corpo.get(tipo) if isinstance(corpo.get(tipo), dict) else {}
                txt = corpo.get("conversation") or (corpo.get("extendedTextMessage") or {}).get("text") or parte.get("caption")
                if txt and str(txt).strip():
                    out["msgs"].append((datetime.fromtimestamp(ts, TZ), str(x.get("pushName") or "?").split()[0], str(txt).strip()))
                elif tipo in ("imageMessage", "audioMessage", "documentMessage", "videoMessage"):
                    out["outros"] += 1
            if pag >= int(num(m.get("pages")) or 1):
                break
            pag += 1
        out["msgs"].sort()
    except (OSError, ValueError, KeyError) as e:
        out["erro"] = f"leitura do grupo falhou: {e}"
    return out


def chegadas(api: Aliv, agora: datetime) -> list[tuple[str, str, float, str, int]] | None:
    """O que chegou em nota de fornecedor nos últimos DIAS_GRUPO dias: (item, unidade, quantidade,
    fornecedor, nº de notas). Só compra de verdade (notas de remessa, débito etc. ficam fora)."""
    import types
    import notas_entrada as ne
    try:
        xmls = ne.Loja.xmls(types.SimpleNamespace(api=api), (agora - timedelta(days=DIAS_GRUPO)).date(), agora.date())
    except Exception as e:
        print(f"aviso: notas da semana indisponíveis: {e}", file=sys.stderr)
        return None
    ns, soma = ne.NS, {}
    for x in xmls.values():
        if x.findtext(f".//{ns}finNFe") not in (None, "1") or x.findtext(f".//{ns}tpNF") == "0":
            continue
        forn = str(x.findtext(f".//{ns}emit/{ns}xNome") or "?")
        for det in x.iter(f"{ns}det"):
            pr = det.find(f"{ns}prod")
            if pr is None or not str(pr.findtext(f"{ns}CFOP") or "").startswith(("51", "61", "54", "64")):
                continue                              # só venda (compra para a loja)
            k = (str(pr.findtext(f"{ns}xProd") or "?").strip(), str(pr.findtext(f"{ns}uCom") or "").strip(), forn)
            q, n = soma.get(k, (0.0, 0))
            soma[k] = (q + num(pr.findtext(f"{ns}qCom")), n + 1)
    return sorted(((k[0], k[1], q, k[2], n) for k, (q, n) in soma.items()), key=lambda t: (t[3].lower(), t[0].lower()))


# ---------------------------------------------------------------- texto e PDF
def resumo(lojas: dict[str, list[Item]], agora: datetime, sol: dict | None = None, sexta: bool = False) -> str:
    if sexta:
        L = [f"⚠️ *Tili — Alerta de sexta: o que falta para o fim de semana* ({agora:%d/%m})"]
        for nome, itens in lojas.items():
            ped = [x for x in itens if x.pedir > 0]
            L.append(f"{nome}: {len(ped)} itens não cobrem o fim de semana (~{brl(sum(x.valor for x in ped))} para repor)")
        if sol and sol.get("grupo"):
            L.append(f"Pedidos da equipe no grupo desde segunda: {len(sol['msgs'])} mensagem(ns).")
        L.append(f"Conta: saída média dos últimos {SEMANAS} fins de semana + {MARGEM:.0%}, contra o estoque de agora. Detalhe no PDF.")
        return "\n".join(L)
    L = [f"🛒 *Tili — Lista de compras da semana* ({agora:%d/%m})"]
    for nome, itens in lojas.items():
        ped = [x for x in itens if x.pedir > 0]
        L.append(f"{nome}: {len(ped)} itens para pedir, ~{brl(sum(x.valor for x in ped))} "
                 f"({len(itens)} insumos com giro)")
    if sol and sol.get("grupo"):
        L.append(f"Pedidos da equipe no grupo (últimos {DIAS_GRUPO} dias): {len(sol['msgs'])} mensagem(ns)"
                 + (f" e {sol['outros']} foto(s)/áudio(s)" if sol["outros"] else "") + ".")
    L.append(f"Mínimo = giro médio das últimas {SEMANAS} semanas + {MARGEM:.0%} de margem. Detalhe no PDF.")
    return "\n".join(L)


CSS = f"""
@page {{ size: A4; margin: 0 }} * {{ box-sizing: border-box }}
body {{ font-family: "Liberation Sans", Arial, Helvetica, sans-serif; color: {PRETO}; margin: 0; font-size: 10pt }}
.pg {{ padding: 12mm 11mm 14mm; page-break-after: always; position: relative; min-height: 297mm }}
.topo {{ display: flex; align-items: center; gap: 4mm; border-bottom: 2.5px solid {VERMELHO}; padding-bottom: 3mm; margin-bottom: 4mm }}
.topo img {{ height: 15mm }} .topo .nome {{ color: {VERMELHO}; font-weight: bold; font-size: 17pt; line-height: 1.05 }}
.topo .sub {{ font-size: 9.5pt; color: #444 }} .topo .dir {{ margin-left: auto; text-align: right; font-size: 9pt; color: #444; line-height: 2 }}
.tag {{ background: {PRETO}; color: {DOURADO}; padding: 1.2mm 3mm; border-radius: 1.5mm; font-size: 9pt; font-weight: bold; letter-spacing: .4px }}
.cards {{ display: flex; gap: 3mm; margin-bottom: 4mm }}
.c {{ flex: 1; border: 1px solid #ddd; border-left: 2mm solid {DOURADO}; border-radius: 2mm; padding: 2.5mm 3mm; background: #fafafa }}
.c .v {{ font-size: 16pt; font-weight: bold }} .c .l {{ font-size: 8.5pt; color: #555 }}
h2 {{ font-size: 11pt; color: {VERMELHO}; margin: 4mm 0 1.5mm }}
table {{ width: 100%; border-collapse: collapse; font-size: 9.2pt }}
th {{ background: {PRETO}; color: #fff; text-align: left; padding: 1.6mm 2mm; font-size: 8.4pt }}
td {{ padding: 1.5mm 2mm; border-bottom: 1px solid #e3e3e3; vertical-align: top }}
td.n, th.n {{ text-align: right; white-space: nowrap }} td.p {{ font-weight: bold; background: #fff4d6 }}
td.nt {{ font-size: 8.2pt; white-space: nowrap; line-height: 1.3 }} td.nt i {{ color: #777; font-style: normal }}
td.nt .up {{ color: {VERMELHO}; font-weight: bold }} td.nt .dn {{ color: #1a7f37; font-weight: bold }}
td.f {{ font-size: 8.4pt; color: #333 }} th:first-child {{ width: 25% }}
tr.cat td {{ background: #f0f0f0; font-weight: bold; color: #333; font-size: 8.6pt }}
.obs {{ font-size: 8.6pt; color: #555; margin-top: 3mm; line-height: 1.35 }} .al {{ color: {VERMELHO}; font-weight: bold }}
.rod {{ position: absolute; left: 0; right: 0; bottom: 0; background: {PRETO}; color: #fff; font-size: 8pt; padding: 2mm 11mm; border-top: 1mm solid {VERMELHO} }}
.rod b {{ color: {DOURADO} }}
"""


def _logo() -> str:
    try:
        from diaristas import _logo_src
        return _logo_src()
    except Exception:
        return ""


def _notas_html(x: Item) -> str:
    """Duas linhas: preço unitário e data de cada uma das 2 últimas notas (a mais nova em cima)."""
    if not x.notas:
        return "<i>sem nota nos últimos meses</i>"
    out = []
    for n, (preco, d, *_r) in enumerate(x.notas):
        seta = ""
        if n == 0 and len(x.notas) == 2 and x.notas[1][0] > 0:
            v = preco / x.notas[1][0] - 1
            if v > 1 or v < -0.5:                      # dobrou ou caiu à metade: quase sempre unidade diferente na nota
                seta = ' <span class="up">⚠ conferir unidade</span>'
            else:
                seta = f' <span class="up">▲{v:.0%}</span>' if v >= 0.01 else f' <span class="dn">▼{-v:.0%}</span>' if v <= -0.01 else ""
        out.append(f"{brl(preco)} <i>· {d:%d/%m/%y}</i>{seta}")
    if x.ref:
        out.append("<i>nota da Pizzaria</i>")
    return "<br>".join(out)


def html_lista(lojas: dict[str, list[Item]], agora: datetime, sol: dict | None = None,
               notas: dict | None = None, sexta: bool = False) -> str:
    e, logo, pgs = html.escape, _logo(), []
    T = ({"sub": "Alerta de sexta · o que falta para o fim de semana", "giro": "Sai no fim de semana", "min": "Precisa ter",
          "h2": "Não cobre o fim de semana — pedir hoje", "c1": "itens que não cobrem o fim de semana", "c2": "valor estimado para repor",
          "c3": f"insumos com saída nos {SEMANAS} fins de semana", "tag": "SEXTA", "vazio": "Nada em falta: o estoque cobre o fim de semana.",
          "obs": f"Sai no fim de semana = média dos últimos {SEMANAS} fins de semana (sexta 16h a segunda 4h) de saída por venda e consumo. "
                 f"Precisa ter = isso × {1 + MARGEM:.2f}. Pedir = o que falta, arredondado para cima. "}
         if sexta else
         {"sub": "Lista de compras da semana", "giro": "Giro/semana", "min": "Mínimo", "h2": "O que pedir", "c1": "itens para pedir",
          "c2": "valor estimado do pedido", "c3": f"insumos com giro nas {SEMANAS} semanas", "tag": "SEMANA DE", "vazio": "Nada para pedir: o estoque cobre o mínimo da semana.",
          "obs": f"Giro = média das últimas {SEMANAS} semanas de saída por venda e consumo (ajuste de balanço e perda não entram). "
                 f"Mínimo = giro × {1 + MARGEM:.2f} ({MARGEM:.0%} de margem). Pedir = mínimo − estoque, arredondado para cima. "})
    for nome, itens in lojas.items():
        ped = [x for x in itens if x.pedir > 0]
        conf = [x for x in itens if x.conferir]
        linhas, cat = [], None
        for x in ped:
            if x.categoria != cat:
                cat = x.categoria
                n_cat = [y for y in ped if y.categoria == cat]
                linhas.append(f'<tr class="cat"><td colspan="8">{e(cat)} · {len(n_cat)} item(ns) · {brl(sum(y.valor for y in n_cat))}</td></tr>')
            linhas.append(
                f"<tr><td>{e(x.nome[:44])}{' <span class=al>⚠</span>' if x.conferir else ''}</td>"
                f"<td class=f>{e(x.fornecedor[:22]) or '—'}</td>"
                f'<td class="n">{qtd(x.giro, x.unidade)}</td><td class="n">{qtd(x.minimo, x.unidade)}</td>'
                f'<td class="n">{qtd(x.estoque, x.unidade)}</td><td class="n p">{qtd(x.pedir, x.unidade)}</td>'
                f'<td class="nt">{_notas_html(x)}</td><td class="n">{brl(x.valor)}</td></tr>')
        tabela = (f"<table><tr><th>Item</th><th>Fornecedor</th><th class=n>{T['giro']}</th><th class=n>{T['min']}</th><th class=n>Estoque</th>"
                  f"<th class=n>PEDIR</th><th>Últimas 2 notas (preço unitário · data)</th><th class=n>Valor</th></tr>"
                  + "".join(linhas) + "</table>") if ped else f"<p>{T['vazio']}</p>"
        obs = (T["obs"] +
               "Valor = quantidade × custo atual do cadastro. Só entram insumos com ficha técnica e saída no período. "
               "Itens agrupados por categoria e, dentro dela, por fornecedor (o da última nota). "
               "Últimas 2 notas = preço por unidade do cadastro e data de emissão das duas últimas notas de compra no ALIV, "
               "a mais nova em cima; ▲ subiu e ▼ caiu em relação à nota anterior; bonificação não conta. "
               "No Sushi, item que a Pizzaria compra e transfere (ex.: Coca) mostra o preço da nota da Pizzaria.")
        if conf:
            obs += (f' <span class="al">⚠ {len(conf)} item(ns) com estoque negativo no ALIV</span> '
                    "(contados como zero): " + e(", ".join(x.nome[:30] for x in conf[:12])) + ("…" if len(conf) > 12 else "") + ".")
        pgs.append(f"""<div class="pg"><div class="topo">{f'<img src="{logo}">' if logo else ''}
<div><div class="nome">Tili {e(nome)}</div><div class="sub">{T['sub']}</div></div>
<div class="dir"><span class="tag">{T['tag']} {agora:%d/%m/%Y}</span><br>gerado em {agora:%d/%m %H:%M}</div></div>
<div class="cards"><div class="c"><div class="v">{len(ped)}</div><div class="l">{T['c1']}</div></div>
<div class="c"><div class="v">{brl(sum(x.valor for x in ped))}</div><div class="l">{T['c2']}</div></div>
<div class="c"><div class="v">{len(itens)}</div><div class="l">{T['c3']}</div></div></div>
<h2>{T['h2']}</h2>{tabela}<div class="obs">{obs}</div>
<div class="rod"><b>Tili</b> · lista de compras · {e(nome)} · {agora:%d/%m/%Y}</div></div>""")
    if sol is not None:
        if sol.get("erro"):
            corpo = f"<p>Não deu para ler o grupo: {e(sol['erro'])}.</p>"
        elif not sol.get("grupo"):
            corpo = ("<p>O número dos relatórios não está em nenhum grupo de solicitação de compras. Grupos em que ele está: "
                     + (e(", ".join(sol["grupos"])) or "nenhum") + ".</p>")
        elif not sol["msgs"]:
            corpo = (f"<p>Nenhum pedido escrito no grupo “{e(sol['grupo'])}” nos últimos {sol.get('dias', DIAS_GRUPO)} dias"
                     + (f" ({sol['outros']} foto(s)/áudio(s), que este relatório não lê)" if sol["outros"] else "") + ".</p>"
                     "<p class=obs>O número dos relatórios entrou no grupo em 06/12/2026 e só guarda o que chega a partir daí. "
                     "Com algumas semanas de histórico, esta seção passa a mostrar cada item pedido, a frequência e a quantidade.</p>")
        else:
            corpo = ("<table><tr><th>Quando</th><th>Quem</th><th>Pedido (como foi escrito)</th></tr>"
                     + "".join(f"<tr><td class=n>{d:%d/%m %H:%M}</td><td>{e(q[:14])}</td><td>{e(t[:600]).replace(chr(10), '<br>')}</td></tr>"
                               for d, q, t in sol["msgs"]) + "</table>"
                     + (f"<div class=obs>{sol['outros']} foto(s)/áudio(s) no grupo não foram lidos.</div>" if sol["outros"] else "")
                     + "<div class=obs>Confira se cada pedido acima já está na lista de cada loja; o que faltar entra na compra da semana.</div>")
        pgs.append(f"""<div class="pg"><div class="topo">{f'<img src="{logo}">' if logo else ''}
<div><div class="nome">Pedidos da equipe</div><div class="sub">Grupo de solicitação de compras · últimos {sol.get('dias', DIAS_GRUPO)} dias</div></div>
<div class="dir"><span class="tag">SEMANA DE {agora:%d/%m/%Y}</span></div></div>
<h2>O que a equipe pediu no grupo</h2>{corpo}
<div class="rod"><b>Tili</b> · lista de compras · pedidos da equipe · {agora:%d/%m/%Y}</div></div>""")
    for nome, ch in (notas or {}).items():
        if ch is None:
            corpo = "<p>Não deu para ler as notas desta semana no ALIV.</p>"
        elif not ch:
            corpo = f"<p>Nenhuma nota de compra emitida para esta loja nos últimos {DIAS_GRUPO} dias.</p>"
        else:
            linhas, f_ant = [], None
            for item, un, q, forn, n in ch:
                if forn != f_ant:
                    f_ant = forn
                    linhas.append(f'<tr class="cat"><td colspan="3">{e(forn[:60])}</td></tr>')
                linhas.append(f'<tr><td>{e(item[:70])}</td><td class="n">{qtd(q, un)}</td><td class="n">{n}</td></tr>')
            corpo = ("<table><tr><th>Item (como veio na nota)</th><th class=n>Quantidade</th><th class=n>Notas</th></tr>"
                     + "".join(linhas) + "</table>")
        pgs.append(f"""<div class="pg"><div class="topo">{f'<img src="{logo}">' if logo else ''}
<div><div class="nome">Tili {e(nome)}</div><div class="sub">O que chegou em nota · últimos {DIAS_GRUPO} dias</div></div>
<div class="dir"><span class="tag">CONFERÊNCIA</span></div></div>
<h2>Chegou em nota de fornecedor</h2>{corpo}
<div class="obs">Use junto com a página “Pedidos da equipe”: o que foi pedido e não aparece aqui não chegou; o que aparece aqui e não foi pedido chegou sem pedido. Esse cruzamento ainda é visual: o automático depende do histórico do grupo.</div>
<div class="rod"><b>Tili</b> · lista de compras · conferência com as notas · {e(nome)} · {agora:%d/%m/%Y}</div></div>""")
    return f'<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>Lista de compras {agora:%d-%m-%Y}</title><style>{CSS}</style></head><body>{"".join(pgs)}</body></html>'


def gerar_pdf(lojas: dict[str, list[Item]], agora: datetime, destino: Path, sol: dict | None = None,
              notas: dict | None = None, sexta: bool = False) -> Path:
    from diaristas import html_para_pdf
    return html_para_pdf(html_lista(lojas, agora, sol, notas, sexta), destino)


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="Lista de compras da semana (ALIV, só leitura)")
    ap.add_argument("--pdf", metavar="ARQ.pdf", help="salva o PDF neste arquivo")
    ap.add_argument("--whatsapp", action="store_true", help="envia o PDF para WHATSAPP_EMERSON e WHATSAPP_JOSUE")
    ap.add_argument("--so-emerson", action="store_true", help="com --whatsapp: envia só para o Emerson (teste)")
    ap.add_argument("--loja", choices=list(LOJAS), help="só uma loja")
    ap.add_argument("--sexta", action="store_true", help="alerta de sexta: o que falta para o fim de semana (PDF curto)")
    a = ap.parse_args()

    agora = datetime.now(TZ)
    lojas: dict[str, list[Item]] = {}
    notas: dict = {}
    envio = None
    apis: dict = {}
    for nome in ([a.loja] if a.loja else list(LOJAS)):
        u, p = LOJAS[nome]
        if not os.environ.get(u) or not os.environ.get(p):
            print(f"ERRO: defina {u} e {p} nas variáveis de ambiente.", file=sys.stderr)
            return 2
        try:
            api = Aliv(os.environ[u], os.environ[p])
            api.login()
            lojas[nome] = coletar(api, agora, janelas_fds(agora) if a.sexta else None)
            if not a.sexta:
                notas[nome] = chegadas(api, agora)
            envio = envio or api
            apis[nome] = api
        except (AlivError, OSError) as e:
            print(f"Tili — Lista de compras {agora:%d/%m} — ERRO no ALIV ({nome})\n\n{e}")
            return 1

    if "Sushi" in lojas:                              # preço de referência do que a Pizzaria compra para o Sushi
        try:
            piz = apis.get("Pizzaria")
            if piz is None:
                piz = Aliv(os.environ[LOJAS["Pizzaria"][0]], os.environ[LOJAS["Pizzaria"][1]])
                piz.login()
            com, sem = referencia_da_pizzaria(piz, lojas["Sushi"], agora)
            lojas["Sushi"] = ordenar(lojas["Sushi"])
            print("\n== Sushi: preço pela nota da Pizzaria\n  " + "\n  ".join(com or ["(nenhum)"])
                  + "\n== Sushi: sem nota nem par na Pizzaria\n  " + "\n  ".join(sem or ["(nenhum)"]), file=sys.stderr)
        except (AlivError, OSError, KeyError) as e:
            print(f"AVISO: referência da Pizzaria não lida ({e}).", file=sys.stderr)
    sol = solicitacoes(envio, agora, max(1, agora.weekday()) if a.sexta else DIAS_GRUPO)
    texto = resumo(lojas, agora, sol, a.sexta)
    print(texto)
    for nome, itens in lojas.items():
        print(f"\n== {nome}", file=sys.stderr)
        for x in itens:
            if x.pedir > 0:
                print(f"  {x.nome[:40]:40} giro {qtd(x.giro, x.unidade):>10} · mín {qtd(x.minimo, x.unidade):>10} · "
                      f"estoque {qtd(x.estoque, x.unidade):>10} · PEDIR {qtd(x.pedir, x.unidade):>10} · "
                      f"{brl(x.valor):>12} · {x.categoria[:14]} · {x.fornecedor[:20]} · notas "
                      + " | ".join(f"{brl(pr)} {d:%d/%m}" for pr, d, *_r in x.notas)
                      + (" ⚠ " + x.conferir if x.conferir else ""), file=sys.stderr)

    pdf = None
    if a.pdf or a.whatsapp:
        destino = Path(a.pdf) if a.pdf else Path(tempfile.mkdtemp()) / f"{'Alerta_fim_de_semana' if a.sexta else 'Lista_compras'}_{agora:%Y-%m-%d}.pdf"
        try:
            pdf = gerar_pdf(lojas, agora, destino, sol, notas, a.sexta)
            print(f"PDF: {pdf}", file=sys.stderr)
        except Exception as e:
            print(f"PDF: não gerado — {e}", file=sys.stderr)
    if not a.whatsapp:
        print("\nWHATSAPP: não enviado (sem --whatsapp).", file=sys.stderr)
        return 0
    enviados = 0
    for var in (DESTINOS[:1] if a.so_emerson else DESTINOS):
        fone = re.sub(r"\D", "", os.environ.get(var, ""))
        if not fone and var != "WHATSAPP_EMERSON":      # sem a variável, usa o número do mesmo nome na lista das despesas
            from previsao_motoboys import fone_remetente   # (igual à previsão de motoboys; em 07/12 o Josué ficou sem a lista)
            fone = re.sub(r"\D", "", fone_remetente(var) or "")
        if not fone:
            print(f"WHATSAPP: {var} não definida — pulado.", file=sys.stderr)
            continue
        try:
            envio.enviar_whatsapp(fone, texto, arquivo=pdf) if pdf else envio.enviar_whatsapp(fone, texto)
            enviados += 1
            print(f"WHATSAPP: enviado para {var}.", file=sys.stderr)
        except (AlivError, OSError) as e:
            print(f"WHATSAPP: {var} falhou — {e}", file=sys.stderr)
    return 0 if enviados else 3


if __name__ == "__main__":
    sys.exit(main())
