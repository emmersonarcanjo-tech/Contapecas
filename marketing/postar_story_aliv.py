"""Publica imagens (JPG) ou vídeo (MP4) como STORY do Instagram pela tela Redes Sociais do ALIV.
Pedido do Emerson em 29/11/2026 ("pode postar pela conta da Tili Pizzaria... nos stories com música"), perfil: @tiliportoseguro,
que está conectado no ALIV da Tili Pizzaria (no ALIV do Sushi o Instagram ligado é outro).

O que o script garante:
  - só publica se o Instagram conectado no ALIV for EXATAMENTE o perfil informado; se for outro, para sem publicar;
  - sai só no story do Instagram: sem feed, sem Facebook e sem legenda (story não leva texto); fica público por 24 horas;
  - manda um arquivo por vez, na ordem, e espera cada um sair antes de mandar o próximo (o ALIV publica a fila a cada minuto);
  - se já houver postagem de hoje feita pelo ALIV, para (evita story repetido), a não ser com --mesmo-assim.
Não apaga nada: story publicado só se apaga no próprio Instagram.

Pelo ALIV não dá para usar a música do Instagram: a música tem de estar dentro do próprio vídeo. Vídeo de story: até 60 segundos e 40 MB.

  python3 postar_story_aliv.py <pizzaria|sushi> <perfil> <arquivo1> [arquivo2 ...]              mostra o que faria (nada publicado)
  python3 postar_story_aliv.py <pizzaria|sushi> <perfil> <arquivo1> [arquivo2 ...] --publicar   publica e confere
"""
import sys, os, json, time, uuid, mimetypes, subprocess, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
sys.path.insert(0, "/workspace/Contapecas/monitor")
from monitor import Aliv, BASE_URL
PUBLICAR = "--publicar" in sys.argv[1:]; MESMO = "--mesmo-assim" in sys.argv[1:]
args = [a for a in sys.argv[1:] if not a.startswith("--")]
if len(args) < 3 or args[0] not in ("pizzaria", "sushi"): print(__doc__); sys.exit(2)
LOJA = args[0]; CRED = {"pizzaria": ("ALIV_USER", "ALIV_PASS"), "sushi": ("ALIV_USER_SUSHI", "ALIV_PASS_SUSHI")}[LOJA]
PERFIL = args[1].lstrip("@").lower(); ARQS = args[2:]; B = "/admin/api/redes-sociais"; HOJE = datetime.now(ZoneInfo("America/Bahia")).date().isoformat()
def parar(m): print("PAREI:", m); sys.exit(1)
for a in ARQS:
    if not os.path.isfile(a): parar(f"arquivo não encontrado: {a}")
    tipo = mimetypes.guess_type(a)[0] or ""
    if tipo not in ("image/jpeg", "video/mp4"): parar(f"só JPG ou MP4: {a}")
    if tipo == "image/jpeg" and os.path.getsize(a) > 8 * 1024 * 1024: parar(f"imagem acima de 8 MB: {a}")
    if tipo == "video/mp4":
        if os.path.getsize(a) > 40 * 1024 * 1024: parar(f"vídeo acima de 40 MB (a tela do ALIV manda em partes; este script não): {a}")
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", a], capture_output=True, text=True).stdout.strip() or 0)
        if not 1 <= dur <= 60: parar(f"vídeo de story tem de ter até 60 segundos (este tem {dur:.1f} s): {a}")
api = Aliv(os.environ[CRED[0]], os.environ[CRED[1]]); api.login(); api.timeout = max(getattr(api, "timeout", 0) or 0, 120)
e = api.get(B + "/estado"); ig = str(e.get("instagram_usuario") or "")
print(f"ALIV da loja {LOJA} | Redes Sociais: conectada={e.get('conectada')} | Página do Facebook: {e.get('page_nome')} | Instagram: @{ig or '(nenhum)'} | precisa reconectar: {e.get('precisa_reconectar')} | último erro: {e.get('ultimo_erro') or 'nenhum'}")
if not e.get("conectada") or e.get("precisa_reconectar"): parar("as redes não estão conectadas no ALIV (ou a Meta pede para autorizar de novo)")
if ig.lower() != PERFIL: parar(f"o Instagram conectado no ALIV é @{ig or '(nenhum)'}, não @{PERFIL}. Nada publicado.")
def lista():
    r = api.get(B + "/posts", {"inicio": HOJE, "fim": HOJE}); return r.get("posts") or [], r.get("resumo") or {}
def linha(p): return {k: (v if not isinstance(v, str) or len(v) <= 90 else v[:90] + "…") for k, v in p.items() if v not in (None, "", [], {})}
posts, resumo = lista(); print(f"postagens de hoje feitas pelo ALIV: {len(posts)} | resumo: {resumo}")
if posts and not MESMO: [print("  ", linha(p)) for p in posts]; parar("já existe postagem de hoje feita pelo ALIV; confira para não repetir story (ou use --mesmo-assim)")
print(f"\nvai sair no STORY do Instagram @{ig} (sem feed, sem Facebook, sem legenda), nesta ordem:")
for n, a in enumerate(ARQS, 1): print(f"  {n}. {os.path.basename(a)} ({os.path.getsize(a) // 1024} KB)")
if not PUBLICAR: print("\nmodo: dry-run (nada publicado)"); sys.exit()
def enviar(arq):                                                      # os mesmos campos que a tela manda em "Nova postagem"
    campos = [("legenda", ""), ("facebook", "false"), ("instagram", "false"), ("story_instagram", "true"), ("story_facebook", "false")]
    bd = uuid.uuid4().hex; corpo = b""
    for k, v in campos: corpo += f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    corpo += f'--{bd}\r\nContent-Disposition: form-data; name="arquivo"; filename="{os.path.basename(arq)}"\r\nContent-Type: {mimetypes.guess_type(arq)[0]}\r\n\r\n'.encode() + open(arq, "rb").read() + b"\r\n" + f"--{bd}--\r\n".encode()
    req = urllib.request.Request(BASE_URL + B + "/posts", data=corpo, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={bd}", "Accept": "application/json"})
    return api._send(req)
FIM_OK = ("publicado",); FIM_RUIM = ("falhou", "cancelado", "parcial")      # situações da tela: agendado, publicando, publicado, parcial, falhou, cancelado
def situacao(p): return str(p.get("status") or p.get("situacao") or "").lower()
antes_ids = {p.get("id") for p in posts}
for n, arq in enumerate(ARQS, 1):
    st, r = enviar(arq); print(f"\n{n}. {os.path.basename(arq)}: envio HTTP {st} | resposta: {json.dumps(r, ensure_ascii=False)[:300] if isinstance(r, (dict, list)) else str(r)[:300]}")
    if st != 200 or (isinstance(r, dict) and r.get("success") is False): parar("o ALIV não aceitou o envio; os próximos não foram enviados")
    novo = None; t0 = time.time()
    ESPERA = 900 if arq.lower().endswith('.mp4') else 300                # vídeo leva alguns minutos processando na Meta
    while time.time() - t0 < ESPERA:                                   # a fila do ALIV roda a cada minuto
        time.sleep(10); ps, _ = lista(); novos = [p for p in ps if p.get("id") not in antes_ids]
        if novos:
            novo = max(novos, key=lambda p: p.get("id") or 0); s = situacao(novo)
            if s in FIM_OK or s in FIM_RUIM: break
    if not novo: parar("o envio foi aceito, mas a postagem não apareceu na lista no tempo de espera; confira no ALIV (Redes Sociais > Postagens) antes de mandar o resto")
    antes_ids.add(novo.get("id")); s = situacao(novo); print(f"   situação: {s or '?'} em {time.time() - t0:.0f} s |", linha(novo))
    if s in FIM_RUIM: parar("esta postagem teve problema; os próximos não foram enviados")
    if s not in FIM_OK: parar("a postagem ainda não saiu no tempo de espera; confira no ALIV antes de mandar o resto")
ps, resumo = lista(); print("\nfim. resumo de hoje:", resumo)
