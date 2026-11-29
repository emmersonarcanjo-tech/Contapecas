"""Publica imagens como STORY do Instagram pela tela Redes Sociais do ALIV (loja do Tili Sushi).
Pedido do Emerson em 29/11/2026 ("consegue postar"), perfil escolhido por ele: @tiliportoseguro.

O que o script garante:
  - só publica se o Instagram conectado no ALIV for EXATAMENTE o perfil informado; se for outro, para sem publicar;
  - sai só no story do Instagram: sem feed, sem Facebook e sem legenda (story não leva texto); fica público por 24 horas;
  - manda um arquivo por vez, na ordem, e espera cada um sair antes de mandar o próximo (o ALIV publica a fila a cada minuto);
  - se já houver postagem de hoje feita pelo ALIV, para (evita story repetido), a não ser com --mesmo-assim.
Não apaga nada: story publicado só se apaga no próprio Instagram.

  python3 postar_story_aliv.py <perfil> <arquivo1> [arquivo2 ...]              mostra o que faria (nada publicado)
  python3 postar_story_aliv.py <perfil> <arquivo1> [arquivo2 ...] --publicar   publica e confere
"""
import sys, os, json, time, uuid, mimetypes, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
sys.path.insert(0, "/workspace/Contapecas/monitor")
from monitor import Aliv, BASE_URL
PUBLICAR = "--publicar" in sys.argv[1:]; MESMO = "--mesmo-assim" in sys.argv[1:]
args = [a for a in sys.argv[1:] if not a.startswith("--")]
if len(args) < 2: print(__doc__); sys.exit(2)
PERFIL = args[0].lstrip("@").lower(); ARQS = args[1:]; B = "/admin/api/redes-sociais"; HOJE = datetime.now(ZoneInfo("America/Bahia")).date().isoformat()
def parar(m): print("PAREI:", m); sys.exit(1)
for a in ARQS:
    if not os.path.isfile(a): parar(f"arquivo não encontrado: {a}")
    if (mimetypes.guess_type(a)[0] or "") != "image/jpeg": parar(f"só JPG (é o que o story do Instagram aceita por aqui): {a}")
    if os.path.getsize(a) > 8 * 1024 * 1024: parar(f"imagem acima de 8 MB: {a}")
api = Aliv(os.environ["ALIV_USER_SUSHI"], os.environ["ALIV_PASS_SUSHI"]); api.login(); api.timeout = max(getattr(api, "timeout", 0) or 0, 120)
e = api.get(B + "/estado"); ig = str(e.get("instagram_usuario") or "")
print(f"ALIV Redes Sociais: conectada={e.get('conectada')} | Página do Facebook: {e.get('page_nome')} | Instagram: @{ig or '(nenhum)'} | precisa reconectar: {e.get('precisa_reconectar')} | último erro: {e.get('ultimo_erro') or 'nenhum'}")
if not e.get("conectada") or e.get("precisa_reconectar"): parar("as redes não estão conectadas no ALIV (ou a Meta pede para autorizar de novo)")
if ig.lower() != PERFIL: parar(f"o Instagram conectado no ALIV é @{ig or '(nenhum)'}, não @{PERFIL}. Nada publicado.")
def lista():
    r = api.get(B + "/posts", {"inicio": HOJE, "fim": HOJE}); return r.get("posts") or [], r.get("resumo") or {}
def linha(p): return {k: p.get(k) for k in ("id", "situacao", "status", "rede", "redes", "story_instagram", "story_facebook", "instagram", "facebook", "erro", "ultimo_erro", "publicado_em", "criado_em") if k in p}
posts, resumo = lista(); print(f"postagens de hoje feitas pelo ALIV: {len(posts)} | resumo: {resumo}")
if posts and not MESMO: [print("  ", linha(p)) for p in posts]; parar("já existe postagem de hoje feita pelo ALIV; confira para não repetir story (ou use --mesmo-assim)")
print(f"\nvai sair no STORY do Instagram @{ig} (sem feed, sem Facebook, sem legenda), nesta ordem:")
for n, a in enumerate(ARQS, 1): print(f"  {n}. {os.path.basename(a)} ({os.path.getsize(a) // 1024} KB)")
if not PUBLICAR: print("\nmodo: dry-run (nada publicado)"); sys.exit()
def enviar(arq):                                                      # os mesmos campos que a tela manda em "Nova postagem"
    campos = [("legenda", ""), ("facebook", "false"), ("instagram", "false"), ("story_instagram", "true"), ("story_facebook", "false")]
    bd = uuid.uuid4().hex; corpo = b""
    for k, v in campos: corpo += f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    corpo += f'--{bd}\r\nContent-Disposition: form-data; name="arquivo"; filename="{os.path.basename(arq)}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + open(arq, "rb").read() + b"\r\n" + f"--{bd}--\r\n".encode()
    req = urllib.request.Request(BASE_URL + B + "/posts", data=corpo, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={bd}", "Accept": "application/json"})
    return api._send(req)
FIM_OK = ("publicad", "conclu", "ok", "sucesso"); FIM_RUIM = ("erro", "falh", "problema", "cancel")
def situacao(p): return str(p.get("situacao") or p.get("status") or "").lower()
antes_ids = {p.get("id") for p in posts}
for n, arq in enumerate(ARQS, 1):
    st, r = enviar(arq); print(f"\n{n}. {os.path.basename(arq)}: envio HTTP {st} | resposta: {json.dumps(r, ensure_ascii=False)[:300] if isinstance(r, (dict, list)) else str(r)[:300]}")
    if st != 200 or (isinstance(r, dict) and r.get("success") is False): parar("o ALIV não aceitou o envio; os próximos não foram enviados")
    novo = None; t0 = time.time()
    while time.time() - t0 < 300:                                      # a fila do ALIV roda a cada minuto
        time.sleep(10); ps, _ = lista(); novos = [p for p in ps if p.get("id") not in antes_ids]
        if novos:
            novo = max(novos, key=lambda p: p.get("id") or 0); s = situacao(novo)
            if any(x in s for x in FIM_OK) or any(x in s for x in FIM_RUIM): break
    if not novo: parar("o envio foi aceito, mas a postagem não apareceu na lista em 5 minutos; confira no ALIV (Redes Sociais > Postagens) antes de mandar o resto")
    antes_ids.add(novo.get("id")); s = situacao(novo); print(f"   situação: {s or '?'} em {time.time() - t0:.0f} s |", linha(novo))
    if any(x in s for x in FIM_RUIM): parar("esta postagem teve problema; os próximos não foram enviados")
    if not any(x in s for x in FIM_OK): parar("a postagem ainda não saiu depois de 5 minutos; confira no ALIV antes de mandar o resto")
ps, resumo = lista(); print("\nfim. resumo de hoje:", resumo)
