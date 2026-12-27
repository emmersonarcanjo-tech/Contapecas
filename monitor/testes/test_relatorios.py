"""Testes sem rede dos relatórios: ALIV de mentira, nenhum dado real. Rodar: python3 -m unittest discover monitor/testes"""
import json
import sys
import threading
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import boletos  # noqa: E402
import comprovantes  # noqa: E402
import guias  # noqa: E402
import monitor  # noqa: E402


class AlivFalso:
    """Sobe um ALIV local: `recusas` primeiros GETs voltam 429; suspenso=True devolve 402 em tudo."""

    def __init__(self, pedidos=0, recusas=0, suspenso=False):
        self.gets, falso = [], self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def responde(self, status, corpo):
                dados = json.dumps(corpo).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(dados)))
                self.end_headers()
                self.wfile.write(dados)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.responde(402 if suspenso else 200, {"message": "Conta inativa."} if suspenso else {})

            def do_GET(self):
                u = urlparse(self.path)
                falso.gets.append(u.path)
                if suspenso:
                    return self.responde(402, {"message": "Conta inativa."})
                if len(falso.gets) <= recusas:
                    return self.responde(429, {"message": "Muitas consultas seguidas da mesma tela", "retry_after": 1})
                if u.path == "/admin/api/orders/audit":
                    q = parse_qs(u.query)
                    por, pag = int(q["limit"][0]), int(q["page"][0])
                    ultima = max(1, -(-pedidos // por))
                    pag = min(pag, ultima)               # como o ALIV: depois do fim, repete a última página
                    ids = range((pag - 1) * por + 1, min(pag * por, pedidos) + 1)
                    return self.responde(200, {"orders": [{"id": i} for i in ids], "has_more": False})
                self.responde(200, {"ok": True})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"


class Consultas(unittest.TestCase):
    def api(self, **k):
        falso = AlivFalso(**k)
        self.addCleanup(falso.srv.server_close)
        self.addCleanup(falso.srv.shutdown)
        antes = monitor.BASE_URL
        monitor.BASE_URL = falso.url
        self.addCleanup(setattr, monitor, "BASE_URL", antes)
        api = monitor.Aliv("u", "p")
        api.ESPERA_429 = (0, 1)
        return falso, api

    def test_429_espera_e_consegue(self):
        falso, api = self.api(recusas=5)                 # antes desistia na 3ª recusa
        self.assertEqual(api.get("/x"), {"ok": True})
        self.assertEqual(len(falso.gets), 6)

    def test_429_em_paralelo_todas_esperam_juntas(self):
        from concurrent.futures import ThreadPoolExecutor
        _, api = self.api(recusas=6)
        api.login()
        with ThreadPoolExecutor(6) as ex:
            self.assertEqual(list(ex.map(lambda i: api.get(f"/x/{i}"), range(20))), [{"ok": True}] * 20)

    def test_suspenso_para_na_hora_e_explica(self):
        falso, api = self.api(suspenso=True)
        with self.assertRaises(monitor.AlivSuspenso) as e:
            api.get("/x")
        self.assertIn("Minha mensalidade", str(e.exception))
        self.assertEqual(falso.gets, [])

    def test_lista_do_dia_para_quando_a_pagina_repete(self):
        for n, gets in ((0, 1), (150, 2), (200, 2), (450, 4)):
            falso, api = self.api(pedidos=n)
            self.assertEqual(len(monitor.pedidos_do_dia(api, date(2026, 12, 25))), n)
            self.assertEqual(len(falso.gets), gets)       # antes: 199


def conta(i, venc, valor=100.0, desc="Compra FORNECEDOR AZUL LTDA - NF 10 (1/3)", **k):
    return {"id": i, "due_date": venc, "amount": valor, "description": desc, **k}


class Boletos(unittest.TestCase):
    HOJE = date(2026, 12, 25)

    def test_com_a_lista_de_segunda(self):
        todas = [("Pizzaria", conta(1, "2026-12-22")), ("Pizzaria", conta(2, "2026-12-23")), ("Sushi", conta(1, "2026-12-25"))]
        fora, abertos = boletos.conferir(todas, self.HOJE, {"Pizzaria:1", "Sushi:1"})
        self.assertEqual([b["id"] for _, b in fora], [2])
        self.assertEqual([(lj, b["id"]) for lj, b in abertos], [("Pizzaria", 1)])

    def test_sem_a_lista_usa_a_data_de_lancamento(self):
        todas = [("Pizzaria", conta(1, "2026-12-22", created_at="2026-12-10T10:00:00")),
                 ("Pizzaria", conta(2, "2026-12-23", created_at="2026-12-22T10:00:00"))]
        fora, abertos = boletos.conferir(todas, self.HOJE, None)
        self.assertEqual(([b["id"] for _, b in fora], [b["id"] for _, b in abertos]), ([2], [1]))

    def test_sem_lista_e_sem_data_nao_inventa(self):
        fora, abertos = boletos.conferir([("Pizzaria", conta(1, "2026-12-22"))], self.HOJE, None)
        self.assertIsNone(fora)
        self.assertEqual(len(abertos), 1)


class Guias(unittest.TestCase):
    G = {"tipo": "ICMS (DAE)", "competencia": "11/2026", "valor": 900.0, "documento": "1990000001", "parcela": None,
         "empresa": "So Delivery (matriz + filial)"}
    ICMS = conta(1, "2026-12-28", 20.0, "ICMS (DAE) 11/2026 — So Delivery (matriz + filial)", document_number="")

    def test_codigo_de_barras(self):
        self.assertEqual(guias.valor_codigo_barras(" 85810000009 1 00000001111 4 22222222222 7 33333333333 3"), 900.0)
        self.assertIsNone(guias.valor_codigo_barras("sem código"))

    def test_segunda_guia_de_icms_entra(self):
        self.assertEqual(guias.situacao(self.G, [self.ICMS], {})[0], "nova")

    def test_mesma_guia_nao_repete(self):
        self.assertEqual(guias.situacao({**self.G, "valor": 20.0}, [self.ICMS], {})[0], "repetida")
        self.assertEqual(guias.situacao(self.G, [conta(2, "2026-12-28", 5.0, "x", document_number="1990000001")], {})[0], "repetida")
        self.assertEqual(guias.situacao(self.G, [], {guias.chave(self.G): {"valor": 900.0}})[0], "repetida")

    def test_outro_valor_fora_do_icms_vai_para_conferir(self):
        das = {**self.G, "tipo": "DAS Simples Nacional"}
        antiga = conta(3, "2026-12-21", 850.0, "DAS Simples Nacional 11/2026 — So Delivery (matriz + filial)")
        self.assertEqual(guias.situacao(das, [antiga], {}), ("conferir", 850.0))


class Comprovantes(unittest.TestCase):
    C = {"wamid": "a", "valor": 100.0, "data": "2026-12-22", "beneficiario": "FORNECEDOR AZUL LTDA"}

    def test_ja_baixado_na_rodada_anterior(self):
        for quando in ("2026-12-22T00:00:00", "2026-12-22 14:10:00", "22/12/2026"):
            pagas = {"Pizzaria": [conta(1, "2026-12-22", paid_at=quando)]}
            self.assertEqual(comprovantes.ja_baixado(self.C, pagas)[1]["id"], 1)

    def test_parcela_antiga_nao_conta(self):
        pagas = {"Pizzaria": [conta(1, "2026-12-15", paid_at="2026-12-15")]}
        self.assertIsNone(comprovantes.ja_baixado(self.C, pagas))
        outro = {"Pizzaria": [conta(2, "2026-12-22", desc="Compra GELO NORTE - NF 9", paid_at="2026-12-22")]}
        self.assertIsNone(comprovantes.ja_baixado(self.C, outro))


if __name__ == "__main__":
    unittest.main()
