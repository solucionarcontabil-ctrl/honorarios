import base64
import io
import json
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from cobranca.models import Cliente

from . import parser, services
from .models import Documento

EX = Path(__file__).parent / "exemplos"


def ler(nome):
    return (EX / nome).read_bytes()


def todos_os_exemplos():
    return [(p.name, p.read_bytes()) for p in sorted(EX.glob("*.xml"))]


class ParserTest(TestCase):
    def test_nfe(self):
        d = parser.ler(ler("nfe_saida.xml"))[0][0]
        self.assertEqual((d["modelo"], d["numero"], d["emissao"]), ("NFE", "1234", date(2026, 10, 15)))
        self.assertEqual(d["valor_total"], Decimal("1000.00"))
        self.assertEqual(d["cfops"], {"5102": "800.00", "5405": "200.00"})
        self.assertEqual(len(d["chave"]), 44)

    def test_cte_tomador_remetente(self):
        d = parser.ler(ler("cte.xml"))[0][0]
        self.assertEqual(d["dest_doc"], "11222333000181")  # toma=0 -> remetente

    def test_nfse_varios_padroes(self):
        self.assertEqual(parser.ler(ler("nfse_nacional.xml"))[0][0]["valor_total"], Decimal("2000.00"))
        self.assertEqual(parser.ler(ler("nfse_abrasf.xml"))[0][0]["dest_doc"], "11222333000181")
        sp = parser.ler(ler("nfse_paulistana.xml"))[0]
        self.assertEqual([d["situacao"] for d in sp], ["AUTORIZADA", "CANCELADA"])

    def test_rejeita_lixo_e_xml_malicioso(self):
        with self.assertRaises(parser.XMLNaoReconhecido):
            parser.ler(b"<qualquer><coisa/></qualquer>")
        bomba = b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><l>&b;</l>'
        with self.assertRaises(parser.XMLNaoReconhecido):
            parser.ler(bomba)


class ImportacaoTest(TestCase):
    def setUp(self):
        self.padaria = Cliente.objects.create(nome="Padaria", documento="11222333000181", regime="SIMPLES")
        self.clinica = Cliente.objects.create(nome="Clínica", documento="45723174000110", regime="PRESUMIDO")

    def test_importa_vincula_e_cancela(self):
        lote = services.importar(todos_os_exemplos())
        self.assertEqual(lote.novos, 8)
        self.assertEqual(lote.eventos, 1)
        self.assertEqual(lote.erros, 0)
        self.assertEqual(Documento.objects.get(numero="1235").situacao, "CANCELADA")
        self.assertEqual(services.emitidas(self.padaria).count(), 2)
        self.assertEqual(set(services.recebidas(self.padaria).values_list("numero", flat=True)), {"555", "99", "2026000045"})
        # faturamento: só a NF-e 1234 autorizada (a 1235 foi cancelada)
        self.assertEqual(services.somar(services.faturamento_qs(self.padaria))["total"], Decimal("1000.00"))

    def test_nao_duplica_e_evento_antes_da_nota(self):
        services.importar([("ev.xml", ler("evento_cancelamento.xml"))])
        lote = services.importar([("a.xml", ler("nfe_cancelar.xml")), ("b.xml", ler("nfe_cancelar.xml"))])
        self.assertEqual((lote.novos, lote.repetidos), (1, 1))
        self.assertEqual(Documento.objects.get().situacao, "CANCELADA")

    def test_zip_e_zip_dentro_de_zip(self):
        interno = io.BytesIO()
        with zipfile.ZipFile(interno, "w") as z:
            z.writestr("cte.xml", ler("cte.xml"))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("pasta/nfe.xml", ler("nfe_saida.xml"))
            z.writestr("__MACOSX/._nfe.xml", b"lixo")
            z.writestr("leia-me.txt", b"ignorar")
            z.writestr("ctes.zip", interno.getvalue())
            z.writestr("ruim.xml", b"<nao-fiscal/>")
        lote = services.importar([("notas.zip", buf.getvalue())])
        self.assertEqual((lote.novos, lote.erros), (2, 1))

    def test_filial_pela_raiz_e_revincular(self):
        services.importar([("p.xml", ler("nfse_paulistana.xml"))])
        mercadinho = Cliente.objects.create(nome="Mercadinho", documento="60701190000104")
        self.assertEqual(services.revincular(), 1)
        self.assertEqual(services.recebidas(mercadinho).count(), 1)

    def test_rbt12(self):
        services.importar([("n.xml", ler("nfe_saida.xml"))])
        linhas, ano = services.faturamento_12m(self.padaria, date(2026, 11, 1))
        self.assertEqual(linhas[-1]["rbt12"], Decimal("1000.00"))   # nov/26 olha out/25..out/26
        self.assertEqual(linhas[-2]["valor"], Decimal("1000.00"))   # out/26
        self.assertEqual(linhas[-2]["rbt12"], Decimal("0"))          # out/26 olha até set/26
        self.assertEqual(ano, Decimal("1000.00"))


class TelasTest(TestCase):
    def setUp(self):
        self.u = get_user_model().objects.create_superuser("admin", "a@a.com", "senha-muito-forte-1")
        self.client.force_login(self.u)
        self.padaria = Cliente.objects.create(nome="Padaria", documento="11222333000181", regime="SIMPLES")

    def test_envio_e_telas(self):
        arqs = [SimpleUploadedFile(n, c, content_type="text/xml") for n, c in todos_os_exemplos()]
        r = self.client.post("/xml/", {"arquivos": arqs})
        self.assertEqual(r.status_code, 302)
        d = Documento.objects.get(numero="1234")
        pk = self.padaria.pk
        for url in ["/xml/", "/xml/?competencia=2026-10", r.url, "/xml/sem-cliente/", f"/xml/nota/{d.pk}/",
                    f"/xml/cliente/{pk}/?competencia=2026-10", f"/xml/cliente/{pk}/?competencia=2026-10&aba=recebidas",
                    f"/xml/cliente/{pk}/faturamento/?ate=2026-11", f"/clientes/{pk}/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        z = self.client.get(f"/xml/cliente/{pk}/?competencia=2026-10&baixar=zip")
        nomes = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        self.assertEqual(len([n for n in nomes if n.startswith("NFE/")]), 2)
        self.assertEqual(len([n for n in nomes if n.startswith("EVENTOS/")]), 1)
        x = self.client.get(f"/xml/cliente/{pk}/?competencia=2026-10&baixar=excel")
        self.assertEqual(x["Content-Type"].split(";")[0], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(self.client.get(f"/xml/nota/{d.pk}/?baixar=1").content, ler("nfe_saida.xml"))


class SiegTest(TestCase):
    """Integração com o cofre da SIEG, com a API simulada (nenhuma chamada de verdade)."""

    def _zip(self, *nomes):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n in nomes:
                z.writestr(n, ler(n))
        return buf.getvalue()

    def _resp(self, status=200, conteudo=b"", json_=None):
        r = mock.Mock(status_code=status, content=conteudo, text=conteudo.decode("latin-1") if conteudo else "")
        r.json = (lambda: json_) if json_ is not None else mock.Mock(side_effect=ValueError)
        return r

    def test_ler_resposta(self):
        from . import sieg
        z = self._zip("nfe_saida.xml")
        self.assertEqual(sieg.ler_resposta(z), z)  # ZIP cru
        self.assertEqual(sieg.ler_resposta(base64.b64encode(z)), z)  # ZIP em Base64 (documentação)
        self.assertEqual(sieg.ler_resposta(json.dumps(base64.b64encode(z).decode()).encode()), z)
        lista = sieg.ler_resposta(json.dumps([base64.b64encode(ler("nfe_saida.xml")).decode()]).encode())
        self.assertEqual(zipfile.ZipFile(io.BytesIO(lista)).namelist(), ["sieg-0.xml"])
        with self.assertRaises(sieg.ErroSieg):
            sieg.ler_resposta(b'{"IsFailure": true, "ErrorMessage": "Chave invalida"}')

    @mock.patch.dict("os.environ", {"SIEG_API_KEY": "chave-de-teste"})
    def test_sincronizacao_baixa_pagina_e_importa(self):
        from . import sieg
        from .models import Documento, SincronizacaoSieg
        chamadas = []

        def post(url, json=None, headers=None, timeout=None):
            chamadas.append((url.rsplit("/", 1)[-1], json, headers))
            if url.endswith("create-jwt"):
                return self._resp(json_="jwt-123")
            if json["TipoXml"] == 1 and json["Skip"] == 0:
                return self._resp(conteudo=base64.b64encode(self._zip("nfe_saida.xml", "nfe_entrada.xml")))
            return self._resp(status=404, conteudo=b"Nenhum arquivo XML localizado")

        sinc = SincronizacaoSieg.objects.create(inicio=date(2026, 1, 1), fim=date(2026, 1, 31))
        with mock.patch("xmls.sieg.requests.post", side_effect=post):
            sieg.executar(sinc, sieg.Cliente(pausa=0, dormir=lambda s: None))
        sinc.refresh_from_db()
        self.assertEqual(sinc.situacao, "OK", sinc.mensagem)
        self.assertEqual(sinc.lote.origem, "SIEG")
        self.assertEqual(sinc.lote.novos, 2)
        self.assertEqual(Documento.objects.count(), 2)
        jwt, primeira = chamadas[0], chamadas[1]
        self.assertEqual(jwt[0], "create-jwt")
        self.assertEqual(jwt[2]["X-API-Key"], "chave-de-teste")
        self.assertEqual(primeira[2]["Authorization"], "Bearer jwt-123")
        self.assertEqual(primeira[1], {"TipoXml": 1, "Take": 50, "Skip": 0, "DataEmissaoInicio": "2026-01-01",
                                       "DataEmissaoFim": "2026-01-31", "BaixarEventos": "true"})
        self.assertEqual([c[1]["TipoXml"] for c in chamadas[1:]], [1, 4, 2, 3])  # um pedido por tipo; só 1 página
        # repetir não duplica
        sinc2 = SincronizacaoSieg.objects.create(inicio=date(2026, 1, 1), fim=date(2026, 1, 31))
        with mock.patch("xmls.sieg.requests.post", side_effect=post):
            sieg.executar(sinc2, sieg.Cliente(pausa=0, dormir=lambda s: None))
        self.assertEqual((Documento.objects.count(), sinc2.lote.repetidos), (2, 2))

    @mock.patch.dict("os.environ", {"SIEG_API_KEY": "chave-recusada"})
    def test_chave_recusada_vira_erro_legivel(self):
        from . import sieg
        from .models import SincronizacaoSieg
        sinc = SincronizacaoSieg.objects.create(inicio=date(2026, 1, 1), fim=date(2026, 1, 31))
        with mock.patch("xmls.sieg.requests.post", return_value=self._resp(status=401, conteudo=b"nao autorizado")):
            sieg.executar(sinc, sieg.Cliente(pausa=0, dormir=lambda s: None))
        self.assertEqual(sinc.situacao, "ERRO")
        self.assertIn("recusou a chave", sinc.mensagem)

    def test_periodo_quebrado_por_mes(self):
        from . import sieg
        self.assertEqual(list(sieg._meses(date(2026, 1, 15), date(2026, 3, 10))),
                         [(date(2026, 1, 15), date(2026, 1, 31)), (date(2026, 2, 1), date(2026, 2, 28)),
                          (date(2026, 3, 1), date(2026, 3, 10))])

    def test_tela_e_comando_agendado(self):
        from django.core.management import call_command

        from .models import SincronizacaoSieg
        u = get_user_model().objects.create_superuser("adm", "a@a.com", "senha-muito-forte-1")
        self.client.force_login(u)
        with mock.patch.dict("os.environ", {"SIEG_API_KEY": ""}):
            self.assertContains(self.client.get("/xml/sieg/"), "Falta a chave da SIEG")
            call_command("sieg_sincronizar", "--agendado")  # sem chave: não faz nada
        self.assertFalse(SincronizacaoSieg.objects.exists())
        with mock.patch.dict("os.environ", {"SIEG_API_KEY": "x"}):
            self.client.post("/xml/sieg/", {"inicio": "2026-01-01", "fim": "2026-02-10"})
            self.client.post("/xml/sieg/", {"inicio": "2026-03-01", "fim": "2099-01-01"})  # futuro: recusado
            pedido = SincronizacaoSieg.objects.get()
            self.assertEqual((pedido.situacao, pedido.pedida_por), ("PENDENTE", u))
            with mock.patch("xmls.sieg.executar") as executar:
                call_command("sieg_sincronizar", "--agendado")
            executar.assert_called_once_with(pedido)
        comum = get_user_model().objects.create_user("comum", password="senha-muito-forte-2")
        self.client.force_login(comum)
        self.assertEqual(self.client.get("/xml/sieg/").status_code, 403)
