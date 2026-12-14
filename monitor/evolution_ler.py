#!/usr/bin/env python3
"""Leitura (SÓ LEITURA) das conversas do número de relatórios da Tili (final 3203) na Evolution
própria — `monitor/whatsapp_canal.json`, bloco "evolution".

Nunca envia, responde nem marca nada: só consulta grupos, mensagens e baixa a mídia.
A chave vai no header `apikey` (EVOLUTION_API_KEY ou segredo de rede do ambiente), como em
`monitor.Aliv._evolution_chamar`. Telefones só aparecem mascarados.
"""
from __future__ import annotations

import base64
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from monitor import Aliv, AlivError  # noqa: E402

TZ = ZoneInfo("America/Bahia")
TIPOS = {"imageMessage": "image", "documentMessage": "document", "documentWithCaptionMessage": "document"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    return re.sub(r"[^a-z0-9]+", " ", "".join(c for c in s if not unicodedata.combining(c)).lower()).strip()


def digitos(jid: str) -> str:
    return re.sub(r"\D", "", str(jid or "").split("@")[0].split(":")[0])


def mesmo_fone(a: str, b: str) -> bool:
    """Compara pelos 8 últimos dígitos (com ou sem 55, com ou sem o 9)."""
    a, b = digitos(a), digitos(b)
    return len(a) >= 8 and len(b) >= 8 and a[-8:] == b[-8:]


class Evolution:
    def __init__(self):
        self._aliv = Aliv("-", "-")
        self.cfg = self._aliv._evolution()
        if not self.cfg:
            raise AlivError("Evolution da Tili desligada em whatsapp_canal.json")
        self.inst = self.cfg["instancia"]
        self._grupos = None

    def _chamar(self, metodo: str, caminho: str, corpo: dict | None = None):
        try:
            st, d = self._aliv._evolution_chamar(self.cfg, metodo, caminho, corpo)
        except OSError as e:
            raise AlivError(f"Evolution: conexão falhou ({e})") from e
        if st not in (200, 201):
            raise AlivError(f"Evolution: HTTP {st} em {caminho.split('/')[2]}")
        return d

    def grupos(self) -> list[dict]:
        if self._grupos is None:
            self._grupos = self._chamar("GET", f"/group/fetchAllGroups/{self.inst}?getParticipants=true") or []
        return self._grupos

    def grupo(self, *palavras: str) -> dict | None:
        """Grupo cujo nome contém todas as palavras (sem acento/maiúscula). None se não houver exatamente um."""
        alvo = [_norm(p) for p in palavras]
        achados = [g for g in self.grupos() if all(p in _norm(g.get("subject")) for p in alvo)]
        return achados[0] if len(achados) == 1 else None

    def enderecos(self, telefone: str) -> list[str]:
        """Endereços (jid) da conversa privada de um telefone: o do número e o @lid (o WhatsApp
        guarda a conversa em um ou outro). O @lid sai da lista de participantes dos grupos."""
        out = []
        for g in self.grupos():
            for p in g.get("participants") or []:
                if mesmo_fone(p.get("phoneNumber"), telefone):
                    for j in (p.get("phoneNumber"), p.get("id")):
                        if j and j not in out:
                            out.append(j)
        if not out:
            d = digitos(telefone)
            if len(d) in (10, 11):
                d = "55" + d
            out.append(f"{d}@s.whatsapp.net")
        # Quem não está em nenhum grupo com o 3203: a conversa privada pode estar guardada no @lid.
        # A lista de conversas traz o @lid e, na última mensagem, o número de verdade (remoteJidAlt).
        try:
            conversas = self._chamar("POST", f"/chat/findChats/{self.inst}", {})
        except AlivError:
            conversas = []
        for c in conversas if isinstance(conversas, list) else []:
            jid = str(c.get("remoteJid") or "")
            alt = str(((c.get("lastMessage") or {}).get("key") or {}).get("remoteJidAlt") or "")
            if jid.endswith("@lid") and mesmo_fone(alt, telefone) and jid not in out:
                out.append(jid)
        return out

    def fone_do_lid(self, jid: str) -> str:
        for g in self.grupos():
            for p in g.get("participants") or []:
                if p.get("id") == jid:
                    return digitos(p.get("phoneNumber"))
        return ""

    def mensagens(self, jid: str, desde: datetime | None = None) -> list[dict]:
        """Mensagens de uma conversa (privada ou grupo), da mais antiga para a mais nova, no formato
        simples que as Rotinas usam: id, de_mim, quando, texto, tipo (text/image/document), nome,
        fone (dígitos, pode vir vazio) e grupo (True/False)."""
        out, pag = [], 1
        while True:
            r = self._chamar("POST", f"/chat/findMessages/{self.inst}",
                             {"where": {"key": {"remoteJid": jid}}, "page": pag, "offset": 200})
            m = r.get("messages") if isinstance(r, dict) else None
            regs = (m or {}).get("records") or []
            for x in regs:
                k, msg = x.get("key") or {}, x.get("message") or {}
                try:
                    dt = datetime.fromtimestamp(int(x.get("messageTimestamp")), TZ)
                except (TypeError, ValueError):
                    continue
                if desde and dt < desde:
                    continue
                tipo_evo = x.get("messageType") or ""
                if tipo_evo == "documentWithCaptionMessage":
                    msg = ((msg.get("documentWithCaptionMessage") or {}).get("message")) or msg
                    midia = msg.get("documentMessage") or {}
                else:
                    midia = msg.get(tipo_evo) if isinstance(msg.get(tipo_evo), dict) else {}
                texto = (msg.get("conversation") or (msg.get("extendedTextMessage") or {}).get("text")
                         or (midia or {}).get("caption") or "")
                grupo = str(k.get("remoteJid") or "").endswith("@g.us")
                quem = (k.get("participantAlt") or k.get("participant") or "") if grupo else (k.get("remoteJid") or "")
                fone = digitos(quem) if quem.endswith("@s.whatsapp.net") else self.fone_do_lid(quem)
                out.append({"id": k.get("id"), "de_mim": bool(k.get("fromMe")), "quando": dt, "texto": texto,
                            "tipo": TIPOS.get(tipo_evo, "text" if texto else "outro"),
                            "mime": (midia or {}).get("mimetype") or "", "nome": x.get("pushName") or "",
                            "fone": fone, "grupo": grupo})
            if pag >= int((m or {}).get("pages") or 1) or not regs:
                break
            pag += 1
        vistos, unicos = set(), []
        for x in sorted(out, key=lambda x: x["quando"]):
            if x["id"] not in vistos:
                vistos.add(x["id"])
                unicos.append(x)
        return unicos

    def baixar(self, msg_id: str) -> tuple[bytes, str]:
        """Baixa a foto/documento de uma mensagem. Devolve (bytes, mimetype)."""
        r = self._chamar("POST", f"/chat/getBase64FromMediaMessage/{self.inst}",
                         {"message": {"key": {"id": msg_id}}, "convertToMp4": False})
        dados = base64.b64decode((r or {}).get("base64") or "")
        if not dados:
            raise AlivError("Evolution: mídia vazia")
        return dados, str((r or {}).get("mimetype") or "")
