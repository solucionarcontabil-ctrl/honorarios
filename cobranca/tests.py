from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from . import asaas, pix, services
from .models import Cliente, Cobranca, Configuracao, Contrato
from .validators import cnpj_valido, cpf_valido


class ValidadoresTest(TestCase):
    def test_documentos(self):
        self.assertTrue(cnpj_valido("11222333000181"))
        self.assertFalse(cnpj_valido("11222333000182"))
        self.assertTrue(cpf_valido("52998224725"))
        self.assertFalse(cpf_valido("11111111111"))


class PixTest(TestCase):
    def test_crc_referencia(self):
        # vetor conhecido do CRC16-CCITT-FALSE
        self.assertEqual(pix.crc16("123456789"), "29B1")

    def test_payload(self):
        p = pix.gerar_payload("fulano@exemplo.com", "Fulano de Tal", "São Paulo", Decimal("123.45"), "HON1")
        self.assertTrue(p.startswith("000201"))
        self.assertIn("br.gov.bcb.pix", p)
        self.assertIn("5406123.45", p)
        self.assertIn("6009SAO PAULO", p)
        self.assertEqual(p[-4:], pix.crc16(p[:-4]))


class BaseTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("admin", "a@a.com", "senha-muito-forte-1")
        self.cliente = Cliente.objects.create(nome="Padaria", documento="11.222.333/0001-81", whatsapp="(11) 99999-8888")
        self.contrato = Contrato.objects.create(
            cliente=self.cliente, valor_mensal=Decimal("500.00"), dia_vencimento=31,
            data_inicio=date(2024, 1, 1), mes_reajuste=1, cobra_13=True, mes_13=12,
        )


class GeracaoTest(BaseTest):
    def test_gera_sem_duplicar_e_13(self):
        criadas = services.gerar_mensalidades(date(2025, 12, 1), self.user)
        self.assertEqual({c.tipo for c in criadas}, {"MENSAL", "13"})
        # vencimento no mês seguinte, dia 31 -> 31/01
        self.assertEqual(criadas[0].vencimento, date(2026, 1, 31))
        self.assertEqual(services.gerar_mensalidades(date(2025, 12, 1), self.user), [])

    def test_dia_31_em_fevereiro(self):
        c = services.gerar_mensalidades(date(2026, 1, 1))[0]
        self.assertEqual(c.vencimento, date(2026, 2, 28))

    def test_contrato_futuro_nao_gera(self):
        self.assertEqual(services.gerar_mensalidades(date(2023, 5, 1)), [])


class EncargosTest(BaseTest):
    def test_multa_e_juros(self):
        c = Cobranca.objects.create(cliente=self.cliente, contrato=self.contrato, competencia=date(2026, 1, 1),
                                    descricao="x", valor=Decimal("1000"), vencimento=date(2026, 2, 10))
        # 30 dias: 2% multa + 1% juros
        self.assertEqual(c.encargos(hoje=date(2026, 3, 12)), Decimal("30.00"))
        self.assertEqual(c.encargos(hoje=date(2026, 2, 10)), Decimal("0.00"))


class ReajusteTest(BaseTest):
    def test_aplicar(self):
        novo = services.aplicar_reajuste(self.contrato, Decimal("4.5"), "01/2025 a 12/2025", self.user)
        self.assertEqual(novo, Decimal("522.50"))
        self.assertEqual(self.contrato.reajustes.count(), 1)

    def test_pendente(self):
        self.assertTrue(self.contrato.reajuste_pendente(date(2026, 1, 15)))
        self.assertFalse(self.contrato.reajuste_pendente(date(2026, 2, 15)))
        self.contrato.ultimo_reajuste = date(2026, 1, 5)
        self.assertFalse(self.contrato.reajuste_pendente(date(2026, 1, 15)))

    def test_ipca_acumulado(self):
        dados = [("01/x", Decimal("0.5"))] * 12
        with mock.patch.object(services, "_bcb", return_value=dados):
            perc, periodo = services.indice_acumulado_12m("IPCA", date(2026, 1, 1))
        self.assertEqual(perc, Decimal("6.1678"))
        self.assertEqual(periodo, "01/2025 a 12/2025")


@override_settings(ASAAS_WEBHOOK_TOKEN="tok123")
class WebhookTest(BaseTest):
    def test_baixa_automatica(self):
        c = Cobranca.objects.create(cliente=self.cliente, competencia=date(2026, 1, 1), descricao="x",
                                    valor=Decimal("500"), vencimento=date(2026, 2, 10), gateway_id="pay_1")
        corpo = {"event": "PAYMENT_RECEIVED", "payment": {"id": "pay_1", "value": 500, "billingType": "PIX", "paymentDate": "2026-02-09"}}
        r = self.client.post("/webhooks/asaas/", corpo, content_type="application/json")
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/webhooks/asaas/", corpo, content_type="application/json", headers={"asaas-access-token": "tok123"})
        self.assertEqual(r.status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.status, Cobranca.PAGA)
        self.assertEqual(c.forma_recebimento, "PIX")


class TelasTest(BaseTest):
    def test_todas_as_telas_abrem(self):
        self.client.force_login(self.user)
        services.gerar_mensalidades(date(2025, 12, 1), self.user)
        c = Cobranca.objects.first()
        with mock.patch.object(services, "_bcb", side_effect=services.IndiceIndisponivel("offline")):
            for url in ["/", "/clientes/", f"/clientes/{self.cliente.pk}/", "/clientes/novo/",
                        f"/clientes/{self.cliente.pk}/honorario/novo/", "/cobrancas/", "/cobrancas/?situacao=todas",
                        "/cobrancas/nova/", f"/cobrancas/{c.pk}/", "/gerar/", "/inadimplencia/",
                        "/reajustes/?mes=2026-01", "/configuracoes/", "/cobrancas/?exportar=csv"]:
                self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_login_obrigatorio(self):
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_baixa_manual_e_recibo(self):
        self.client.force_login(self.user)
        c = services.gerar_mensalidades(date(2026, 1, 1))[0]
        r = self.client.post(f"/cobrancas/{c.pk}/baixa/", {"data_pagamento": "2026-02-05", "valor_pago": "500,00", "forma": "PIX"})
        self.assertEqual(r.status_code, 302)
        c.refresh_from_db()
        self.assertEqual(c.status, Cobranca.PAGA)
        self.assertEqual(c.baixado_por, self.user)
        self.assertEqual(self.client.get(f"/cobrancas/{c.pk}/recibo/").status_code, 200)

    def test_pix_proprio(self):
        self.client.force_login(self.user)
        cfg = Configuracao.atual()
        cfg.chave_pix, cfg.nome_recebedor_pix = "11222333000181", "ESCRITORIO"
        cfg.save()
        c = services.gerar_mensalidades(date(2026, 1, 1))[0]
        self.client.post(f"/cobrancas/{c.pk}/pix/")
        c.refresh_from_db()
        self.assertTrue(c.pix_copia_cola.startswith("000201"))
        self.assertIn("<svg", self.client.get(f"/cobrancas/{c.pk}/").content.decode())

    def test_mensagem_whatsapp(self):
        c = services.gerar_mensalidades(date(2026, 1, 1))[0]
        self.assertIn("wa.me/5511999998888", services.link_whatsapp(c))
        self.assertIn("janeiro/2026", services.montar_mensagem(c))


class ImportacaoDominioTest(TestCase):
    """Relatório 'Empresas — dados cadastrais' do Domínio (dados fictícios no mesmo formato)."""

    def ficha(self, codigo, razao, doc, email="", inicio="10/02/2020"):
        v = [""] * 21

        def l(a, b="", c="", d=""):
            row = list(v)
            row[0], row[7], row[12], row[15] = a, b, c, d
            return row
        return [l("EMPRESAS"), l("DADOS CADASTRAIS"), l("Código:", float(codigo), "Data da inscrição:", "01/01/2020"),
                l("Razão social:", razao, "Natureza Jurídica:", "Sociedade Empresária Limitada"),
                l("Nome fantasia:", razao.split()[0], "Contador:", "FULANO DE TAL"),
                l("Endereço:", "RUA A", "Início atividades:", inicio), l("Número:", "10"), l("Município:", "SAO PAULO"),
                l("UF:", "SP"), l("CEP:", "01001000"), l("Telefone:", "(11) 2222-3333"), l("E-mail:", email),
                l("CNPJ/CPF/CEI/CAEPF:", doc), l("Insc. municipal:", "1.234.567-8", "CNAE 2.3:", "5611-2/01"),
                l("QUADRO SOCIETÁRIO"), l("MÓDULOS UTILIZADOS"), ["Módulos:", "Contabilidade, Folha"] + [""] * 19]

    def test_fichas_viram_clientes(self):
        from datetime import date
        self.fulano = get_user_model().objects.create_user("fulano", first_name="Fulano", last_name="de Tal")

        from fiscal.models import PerfilFiscal

        from .importacao import fichas_para_tabela, importar, mapear_cabecalho, normalizar_documento
        linhas = [[""] * 21] * 5 + self.ficha(12, "PADARIA PAO QUENTE LTDA", "11.222.333/0001-81", "a@a.com") \
            + self.ficha(15, "CLINICA SORRISO", "45.723.174/0001-10")
        tabela = fichas_para_tabela(linhas)
        self.assertEqual(len(tabela), 3)
        mapa = mapear_cabecalho(tabela[0])
        self.assertEqual(normalizar_documento(tabela[1][mapa["documento"]]), "11222333000181")
        # passa pelo mesmo caminho da tela (analisar com o conteúdo já convertido em linhas)
        from . import importacao
        orig = importacao.ler_linhas
        importacao.ler_linhas = lambda n, c: linhas
        try:
            analisadas, mapa, erro = importacao.analisar("empresas.xls", b"")
        finally:
            importacao.ler_linhas = orig
        self.assertIsNone(erro)
        self.assertEqual([a["situacao"] for a in analisadas], ["novo", "novo"])
        importar(analisadas)
        p = Cliente.objects.get(documento="11222333000181")
        self.assertEqual((p.regime, p.cidade, p.cep, p.inscricao_municipal), ("OUTRO", "SAO PAULO", "01001000", "1.234.567-8"))
        self.assertEqual(p.responsavel, self.fulano)  # "Contador: FULANO DE TAL" → usuário Fulano de Tal
        self.assertIn("CNAE 2.3 5611-2/01", p.observacoes)
        self.assertIn("Código 12", p.observacoes)
        self.assertEqual(PerfilFiscal.objects.get(cliente=p).data_inicio_atividade, date(2020, 2, 10))

    TEXTO_PDF = """Empresa:          PADARIA PAO QUENTE LTDA                                  Página:          1/3


Código:                  12                                             Data da inscrição:     01/01/2020
Razão social:            PADARIA PAO QUENTE LTDA                        Natureza Jurídica:     Sociedade Empresária Limitada
Nome fantasia:                                                          Contador:              FULANO DE TAL
Endereço:                RUA A                                          Cliente desde:         01/01/2020
Número:                  10                                             Situação:              Ativa
Município:               SAO PAULO                                      Data da situação:
UF:                      SP                                             Motivo:                Outras
CNPJ/CPF/CEI/CAEPF:      11.222.333/0001-81                             Data de registro:
Sistema licenciado para ESCRITORIO
Empresa:          CLINICA SORRISO                                          Página:          2/3
Código:                  15                                             Data da inscrição:     01/01/2020
Razão social:            CLINICA SORRISO                                Natureza Jurídica:
Nome fantasia:           CLINICA                                        Contador:              FULANO DE TAL
Número:                  5                                              Situação:              Inativa
CNPJ/CPF/CEI/CAEPF:      45.723.174/0001-10                             Data de registro:
Empresa:          EMPRESA PADRÃO - SIMPLES NACIONAL                        Página:          3/3
Código:                  9992                                           Data da inscrição:     01/01/2010
Razão social:            EMPRESA PADRÃO - SIMPLES NACIONAL              Natureza Jurídica:
Nome fantasia:                                                          Contador:              FULANO DE TAL
Número:                  1                                              Situação:              Ativa
CNPJ/CPF/CEI/CAEPF:      11.444.777/0001-61                             Data de registro:
"""

    def test_pdf_do_dominio(self):
        """PDF 'Empresas — dados cadastrais': inativas e modelos ficam fora; desmarcado na prévia não entra."""
        from . import historico
        fulano = get_user_model().objects.create_superuser("fulano", "f@f.com", "senha-muito-forte-1",
                                                          first_name="Fulano", last_name="de Tal")
        outro = get_user_model().objects.create_user("outro", first_name="Outro", last_name="Usuario")
        self.client.force_login(fulano)
        from django.core.files.uploadedfile import SimpleUploadedFile
        with mock.patch.object(historico, "_texto_pdf", return_value=self.TEXTO_PDF):
            r = self.client.post("/clientes/importar/", {
                "arquivo": SimpleUploadedFile("Empresas.pdf", b"%PDF-1.4 teste"), "responsavel": outro.pk})
        self.assertContains(r, "inativa no Domínio")
        self.assertContains(r, "empresa-modelo do Domínio")
        situacoes = [l["situacao"] for l in r.context["linhas"]]
        self.assertEqual(situacoes, ["novo", "ignorado", "ignorado"])
        self.client.post("/clientes/importar/", {"confirmar": "1", "selecao": "1", "incluir": ["0"]})
        p = Cliente.objects.get(documento="11222333000181")
        self.assertEqual(p.responsavel, fulano)  # o Contador da ficha vale mais que o responsável padrão da tela
        self.assertIn("Código 12", p.observacoes)
        self.assertEqual(p.codigo, 12)
        self.assertEqual(Cliente.objects.count(), 1)
        # o número do Domínio aparece no seletor de empresa e serve na busca
        self.assertContains(self.client.get("/clientes/?q=12"), "PADARIA PAO QUENTE")
        self.assertContains(self.client.get("/"), "12 · PADARIA PAO QUENTE LTDA")

    def test_codigo_das_observacoes(self):
        """Clientes cadastrados antes do campo código: a migração pega o 'Código N' das observações."""
        import importlib

        from django.apps import apps
        mig = importlib.import_module("cobranca.migrations.0007_codigo_cliente")
        a = Cliente.objects.create(nome="ASSATOSHI TAMINATO", documento="11222333000181", observacoes="Importado do Domínio — Código 27; CNAE x")
        b = Cliente.objects.create(nome="B", documento="45723174000110", observacoes="Código 27 repetido")
        c = Cliente.objects.create(nome="C", documento="11444777000161", observacoes="Código de acesso ao portal")
        mig.codigo_das_observacoes(apps, None)
        a.refresh_from_db(); b.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((a.codigo, b.codigo, c.codigo), (27, None, None))
        # o código manda na hora de ligar o histórico do Domínio
        from . import historico
        itens = historico.casar([{"codigo": 27, "nome": "ASSATOSHI TAMINATO"}])
        self.assertEqual(itens[0]["cliente"], a)

    def test_pdf_desmarcado_nao_entra(self):
        from . import historico
        u = get_user_model().objects.create_superuser("fulano", "f@f.com", "senha-muito-forte-1")
        self.client.force_login(u)
        from django.core.files.uploadedfile import SimpleUploadedFile
        with mock.patch.object(historico, "_texto_pdf", return_value=self.TEXTO_PDF):
            self.client.post("/clientes/importar/", {"arquivo": SimpleUploadedFile("Empresas.pdf", b"%PDF-1.4 x")})
        self.client.post("/clientes/importar/", {"confirmar": "1", "selecao": "1"})
        self.assertFalse(Cliente.objects.exists())

    def test_completar_em_lote(self):
        from obrigacoes.models import ClienteObrigacao
        u = get_user_model().objects.create_superuser("contador", "c@c.com", "senha-muito-forte-1")
        c = Cliente.objects.create(nome="Padaria", documento="11222333000181", regime="OUTRO")
        self.client.force_login(u)
        self.assertContains(self.client.get("/clientes/completar/"), "Padaria")
        self.client.post("/clientes/completar/", {"ids": [c.pk], f"regime_{c.pk}": "SIMPLES", f"resp_{c.pk}": u.pk,
                                                  f"func_{c.pk}": "on", f"valor_{c.pk}": "1.250,00", f"dia_{c.pk}": "5",
                                                  "aplicar_obrigacoes": "on"})
        c.refresh_from_db()
        self.assertEqual((c.regime, c.responsavel, c.tem_funcionarios), ("SIMPLES", u, True))
        ct = c.contratos.get()
        self.assertEqual((ct.valor_mensal, ct.dia_vencimento), (Decimal("1250.00"), 5))
        self.assertTrue(ClienteObrigacao.objects.filter(cliente=c, obrigacao__sigla="ESOCIAL").exists())
        self.assertNotContains(self.client.get("/clientes/completar/"), "11.222.333/0001-81")  # saiu dos incompletos


class ImportacaoRegimeTest(TestCase):
    """Planilha de regime: cabeçalho 'CNPJ / CPF', regime por cliente, conferências de coerência."""

    def planilha(self, linhas):
        import io as _io

        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.append(["Regime tributário por empresa"])
        ws.append([])
        ws.append(["Código", "Razão social", "CNPJ / CPF", "Natureza jurídica", "Município / UF", "CNAE", "Atividade",
                    "Regime tributário"])
        for l in linhas:
            ws.append(l)
        buf = _io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_atualiza_outro_e_barra_incoerencias(self):
        from .importacao import analisar, importar
        Cliente.objects.create(nome="Padaria", documento="11222333000181", regime="OUTRO")
        Cliente.objects.create(nome="Clínica", documento="45723174000110", regime="REAL")  # já definido: não mexe
        Cliente.objects.create(nome="Associação X", documento="52998224725", regime="PF")
        Cliente.objects.create(nome="Associação Y", documento="60701190000104", regime="OUTRO")
        Cliente.objects.create(nome="Associação Z", documento="33000167000101", regime="OUTRO")
        arq = self.planilha([
            [1, "PADARIA", "11.222.333/0001-81", "Sociedade Empresária Limitada", "SP", "", "", "Simples Nacional"],
            [2, "CLINICA", "45.723.174/0001-10", "Sociedade Simples Limitada", "SP", "", "", "Lucro Presumido"],
            [3, "ASSOC X", "529.982.247-25", "Associação Privada", "SP", "", "", "Simples Nacional"],
            [4, "ASSOC Y", "60.701.190/0001-04", "Associação Privada", "SP", "", "", "Simples Nacional"],
            [5, "ASSOC Z", "33.000.167/0001-01", "Associação Privada", "SP", "", "", "Lucro Presumido"]])
        linhas, mapa, erro = analisar("regime.xlsx", arq)
        self.assertIsNone(erro)
        motivos = {l["dados"]["documento"]: l["motivo"] for l in linhas}
        self.assertIn("CPF não pode", motivos["52998224725"])
        self.assertIn("não pode optar pelo Simples", motivos["60701190000104"])
        self.assertIn("imune/isenta", motivos["33000167000101"])
        importar(linhas)
        reg = dict(Cliente.objects.values_list("documento", "regime"))
        self.assertEqual(reg, {"11222333000181": "SIMPLES", "45723174000110": "REAL", "52998224725": "PF",
                               "60701190000104": "OUTRO", "33000167000101": "PRESUMIDO"})
        self.assertTrue([l for l in linhas if l.get("regime_aplicado")])


class LoginTest(TestCase):
    def test_login_ignora_maiusculas_e_espacos(self):
        get_user_model().objects.create_user("william", password="senha-muito-forte-1")
        self.assertTrue(self.client.login(username=" William ", password="senha-muito-forte-1"))
        self.assertFalse(self.client.login(username="william", password="errada"))

    def test_redefinir_senha(self):
        from unittest import mock

        from django.core.management import call_command
        u = get_user_model().objects.create_user("william", password="senha-antiga-12345")
        with mock.patch("builtins.input", return_value="WILLIAM"), \
                mock.patch("getpass.getpass", return_value="senha-nova-forte-987"):
            call_command("redefinir_senha", stdout=open("/dev/null", "w"))
        u.refresh_from_db()
        self.assertTrue(u.check_password("senha-nova-forte-987"))


class EmpresaAtivaTest(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.a = Cliente.objects.create(nome="Alfa Ltda", documento="11222333000181")
        self.b = Cliente.objects.create(nome="Beta Ltda", documento="11444777000161")
        self.client.force_login(get_user_model().objects.create_user("eq", password="x"))

    def test_abrir_tela_do_cliente_ativa_a_empresa(self):
        r = self.client.get(f"/folha/{self.a.pk}/")
        self.assertEqual(self.client.session["empresa_ativa"], self.a.pk)
        self.assertContains(self.client.get("/"), "Alfa Ltda")
        self.assertTrue(r.status_code in (200, 302))

    def test_trocar_empresa_mantem_a_tela(self):
        self.client.get(f"/folha/{self.a.pk}/")
        r = self.client.post("/empresa/ativar/", {"cliente": self.b.pk, "proximo": f"/folha/{self.a.pk}/"})
        self.assertRedirects(r, f"/folha/{self.b.pk}/", fetch_redirect_response=False)
        self.assertEqual(self.client.session["empresa_ativa"], self.b.pk)
        r = self.client.post("/empresa/ativar/", {"cliente": "", "proximo": "//site-externo"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        self.assertNotIn("empresa_ativa", self.client.session)

    @mock.patch("cobranca.ativa.timezone.localdate", return_value=date(2026, 12, 14))
    def test_ano_de_trabalho(self, _hoje):
        from .ativa import competencia_do_ano
        self.client.post("/competencia/", {"ano": "2026"})
        self.assertEqual(self.client.session["ano"], 2026)
        r = self.client.post("/competencia/", {"acao": "proximo", "proximo": "/obrigacoes/?mes=2026-12&x=1"})
        self.assertEqual(self.client.session["ano"], 2027)
        self.assertRedirects(r, "/obrigacoes/?mes=2027-01&x=1", fetch_redirect_response=False)  # ano futuro: janeiro
        self.client.post("/competencia/", {"acao": "anterior"})
        self.client.post("/competencia/", {"acao": "anterior"})
        self.assertEqual(self.client.session["ano"], 2025)
        self.assertEqual(competencia_do_ano(2025), date(2025, 12, 1))  # ano passado: dezembro
        self.assertEqual(competencia_do_ano(2026), date(2026, 12, 1))  # ano corrente: mês atual
        r = self.client.get("/")
        self.assertContains(r, 'value="2025" selected')
        self.assertNotContains(r, 'name="mes"')
        # sessão antiga (mês e ano) continua valendo pelo ano
        sessao = self.client.session
        del sessao["ano"]
        sessao["competencia"] = "2024-05"
        sessao.save()
        self.assertContains(self.client.get("/"), 'value="2024" selected')

    def test_menu_marca_item_atual(self):
        r = self.client.get("/referencias/")
        ativos = [i["rotulo"] for _, itens in r.context["menu"] for i in itens if i["ativo"]]
        self.assertEqual(ativos, ["Tabelas de referência"])
        self.assertNotContains(r, "Importar do Phoenix")  # só administrador

    def test_integracoes(self):
        self.assertContains(self.client.get("/integracoes/"), "Integra Contador")


class ContasRecebimentoTest(TestCase):
    def setUp(self):
        from .models import ContaRecebimento
        U = get_user_model()
        self.william = U.objects.create_user("william", password="x", first_name="William", is_staff=True)
        self.washington = U.objects.create_user("washington", password="x", first_name="Washington")
        self.cw = ContaRecebimento.objects.create(nome="William", responsavel=self.william, nome_titular="William França",
                                                  chave_pix="william@exemplo.com", dados_bancarios="Banco 1 ag 1 cc 1")
        self.cp = ContaRecebimento.objects.create(nome="Washington", responsavel=self.washington,
                                                  nome_titular="Washington Luiz", chave_pix="52998224725",
                                                  documento="529.982.247-25", asaas_variavel="ASAAS_API_KEY_WASHINGTON")
        self.c1 = Cliente.objects.create(nome="Do William", documento="11222333000181", responsavel=self.william)
        self.c2 = Cliente.objects.create(nome="Do Washington", documento="11444777000161", responsavel=self.washington)

    def cobranca(self, cliente):
        return Cobranca.objects.create(cliente=cliente, competencia=date(2026, 11, 1), descricao="Honorário",
                                       valor=Decimal("500"), vencimento=date(2026, 12, 10))

    def test_conta_vem_do_responsavel_ou_do_cliente(self):
        self.assertEqual(self.cobranca(self.c1).conta_recebimento, self.cw)
        self.assertEqual(self.cobranca(self.c2).conta_recebimento, self.cp)
        self.c2.conta_recebimento = self.cw
        self.c2.save()
        self.assertEqual(self.cobranca(self.c2).conta_recebimento, self.cw)
        self.assertEqual(self.cp.titular, "WASHINGTON LUIZ")
        self.assertEqual(self.cw.titular, "WILLIAM FRANCA")

    def test_pix_sai_na_conta_certa(self):
        self.client.force_login(self.william)
        c = self.cobranca(self.c2)
        self.client.post(f"/cobrancas/{c.pk}/pix/")
        c.refresh_from_db()
        self.assertIn("52998224725", c.pix_copia_cola)
        self.assertIn("WASHINGTON LUIZ", c.pix_copia_cola)
        self.assertNotIn("william@exemplo.com", c.pix_copia_cola)

    def test_mensagem_traz_dados_bancarios(self):
        self.assertIn("Banco 1 ag 1 cc 1", services.montar_mensagem(self.cobranca(self.c1)))

    def test_recibo_no_nome_do_titular(self):
        self.client.force_login(self.william)
        c = self.cobranca(self.c2)
        c.registrar_pagamento(date(2026, 12, 5), Decimal("500"), "PIX")
        r = self.client.get(f"/cobrancas/{c.pk}/recibo/")
        self.assertContains(r, "Washington Luiz")
        self.assertContains(r, "529.982.247-25")

    def test_asaas_usa_a_chave_da_conta(self):
        with mock.patch.dict("os.environ", {"ASAAS_API_KEY_WASHINGTON": "chave-teste"}), \
                override_settings(ASAAS_API_KEY=""):
            self.assertTrue(asaas.configurado(self.cp))
            self.assertFalse(asaas.configurado(self.cw))
            with self.assertRaises(asaas.AsaasErro):
                asaas.emitir(self.cobranca(self.c1))
            with mock.patch("cobranca.asaas.requests.request") as req:
                req.return_value.status_code = 200
                req.return_value.content = b"1"
                req.return_value.json.return_value = {"id": "pay_1", "data": [{"id": "cus_1"}], "payload": "x"}
                asaas.emitir(self.cobranca(self.c2))
                self.assertTrue(all(ch.kwargs["headers"]["access_token"] == "chave-teste" for ch in req.call_args_list))

    def test_variavel_do_asaas_restrita(self):
        from .models import ContaRecebimento
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            ContaRecebimento(nome="x", nome_titular="x", asaas_variavel="SECRET_KEY").full_clean()

    def test_tela_e_filtro(self):
        self.client.force_login(self.william)
        r = self.client.post("/configuracoes/contas/", {"nome": "Escritório", "nome_titular": "Solucionar Contábil",
                                                         "documento": "11.222.333/0001-81", "cidade": "SANTOS",
                                                         "padrao": "on", "ativa": "on"})
        self.assertRedirects(r, "/configuracoes/contas/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/configuracoes/contas/"), "Solucionar Contábil")
        self.cobranca(self.c1)
        self.cobranca(self.c2)
        r = self.client.get(f"/cobrancas/?situacao=todas&conta={self.cp.pk}")
        self.assertContains(r, "Do Washington</a>")
        self.assertNotContains(r, "Do William</a>")
        self.client.force_login(self.washington)
        self.assertEqual(self.client.get("/configuracoes/contas/").status_code, 403)


TEXTO_RELACAO = """SILVEIRA FRANCA SERVICOS CONTABEIS LTDA
RELAÇÃO DE RECEBIMENTOS
Cliente: 12 Nome: ALFA COMERCIO DE PECAS LT
01/2026 254 1/1 02/02/2026 900,00 0,00 900,00 19/03/2026 0,00 0,00 0,00 900,00
02/2026 282 1/1 02/03/2026 900,00 0,00 900,00 19/03/2026 0,00 0,00 0,00 900,00
02/2026 290 1/1 10/03/2026 120,00 0,00 120,00 11/03/2026 0,00 0,00 0,00 120,00
04/2026 344 1/1 30/04/2026 1.350,00 0,00 1.350,00 21/05/2026 5,00 0,00 0,00 1.355,00
Total do cliente: 3.270,00 0,00 3.270,00 0,00 0,00 0,00 3.275,00
Cliente: 25 Nome: NAO CADASTRADO LTDA
04/2026 345 1/1 11/05/2026 575,00 0,00 575,00 21/05/2026 0,00 0,00 0,00 575,00
"""

# versão detalhada por evento (como sai do pdftotext -layout)
TEXTO_DETALHADO = """                    RELAÇÃO DE RECEBIMENTOS
Cliente:     12               Nome:     ALFA COMERCIO DE PECAS LT

   01/2026      254       1/1   02/02/2026      900,00     0,00     900,00   19/03/2026        1 HONORÁRIOS              900,00     0,00       0,00           0,00       900,00
                                                                              Total do recebimento:     0,00       0,00           0,00       900,00
   03/2026      314       1/1   10/04/2026    1.150,00     0,00   1.150,00   17/04/2026        4 IRPJ                    250,00     0,00       0,00           0,00       250,00
                                                                                               1 HONORÁRIOS              900,00     0,00       0,00           0,00       900,00
   04/2026      344       1/1   30/04/2026    1.350,00     0,00   1.350,00   21/05/2026        1 HONORÁRIOS              900,00     0,00       0,00           0,00       900,00
                                                                                              26 13. MENSALIDADE 2026 - 1. PARCELA     450,00     0,00       0,00           0,00       450,00
   05/2026      400       1/1   30/05/2026      900,00     0,00     900,00   01/06/2026        1 HONORÁRIOS              900,00     0,00       0,00           0,00       100,00
"""


class HistoricoDominioTest(TestCase):
    def setUp(self):
        self.c = Cliente.objects.create(nome="ALFA COMERCIO DE PECAS LTDA", documento="11222333000181",
                                        observacoes="Importado do Domínio — Código 12; Contador X")

    def ler(self, texto=TEXTO_RELACAO):
        from . import historico
        with mock.patch.object(historico, "_texto_pdf", return_value=texto):
            return historico.ler(b"%PDF-1.4 teste")

    def test_leitura_e_casamento(self):
        from . import historico
        d = self.ler()
        self.assertEqual([x["codigo"] for x in d["clientes"]], [12, 25])
        self.assertEqual(d["clientes"][0]["parcelas"][3]["eventos"][0]["recebido"], Decimal("1355.00"))
        historico.casar(d["clientes"])
        self.assertEqual(d["clientes"][0]["cliente"], self.c)
        self.assertIsNone(d["clientes"][1]["cliente"])
        with self.assertRaises(historico.ArquivoInvalido):
            historico.ler(b"nao e pdf")

    def test_importacao_resumida(self):
        from . import historico
        d = self.ler()
        esc = {0: {"cliente": self.c.pk, "meses": "aberto"}, 1: {"cliente": None}}
        r = historico.importar(d, esc, simular=True)
        self.assertFalse(Cobranca.objects.exists())
        self.assertEqual(r["totais"]["fixos"] + r["totais"]["avulsos"], 4)
        historico.importar(d, esc)
        pagas = Cobranca.objects.filter(cliente=self.c, status=Cobranca.PAGA)
        self.assertEqual(pagas.count(), 4)
        self.assertEqual(pagas.get(tipo="AVULSO").valor, Decimal("120.00"))  # 2º lançamento de fevereiro
        self.assertEqual(pagas.get(competencia=date(2026, 4, 1)).valor_pago, Decimal("1355.00"))
        aberta = Cobranca.objects.get(cliente=self.c, status=Cobranca.ABERTA)
        self.assertEqual((aberta.competencia, aberta.valor, aberta.vencimento), (date(2026, 3, 1), Decimal("900.00"), date(2026, 4, 2)))
        contrato = self.c.contratos.get()
        self.assertEqual((contrato.valor_mensal, contrato.cobra_13), (Decimal("900.00"), False))
        r = historico.importar(d, esc)  # repetir não duplica
        self.assertEqual(r["totais"]["existentes"], 4)
        self.assertEqual(Cobranca.objects.filter(cliente=self.c).count(), 5)

    def test_detalhado_por_evento(self):
        from . import historico
        d = self.ler(TEXTO_DETALHADO)
        r = historico.importar(d, {0: {"cliente": self.c.pk, "meses": "pago", "dezembro": True}})
        q = Cobranca.objects.filter(cliente=self.c)
        self.assertEqual(q.get(tipo="AVULSO", competencia=date(2026, 3, 1), status=Cobranca.PAGA).descricao, "Irpj — 03/2026")
        self.assertEqual(q.get(tipo="13").valor_pago, Decimal("450.00"))
        self.assertEqual(q.filter(tipo="MENSAL", status=Cobranca.PAGA).count(), 5)  # jan, mar, abr, mai (parcial) + fev adiantado
        fev = q.get(tipo="MENSAL", competencia=date(2026, 2, 1))
        self.assertIn("adiantado", fev.observacoes)
        # maio: recebeu 100 de 900 → pago 100 e saldo 800 em aberto
        self.assertEqual(q.get(competencia=date(2026, 5, 1), tipo="MENSAL").valor_pago, Decimal("100.00"))
        self.assertEqual(q.get(competencia=date(2026, 5, 1), tipo="AVULSO", status=Cobranca.ABERTA).valor, Decimal("800.00"))
        dez = q.get(competencia=date(2026, 12, 1))
        self.assertEqual((dez.status, dez.valor), (Cobranca.ABERTA, Decimal("900.00")))
        self.assertEqual(r["totais"]["parciais"], 1)
        r = historico.importar(d, {0: {"cliente": self.c.pk, "meses": "pago", "dezembro": True}})
        self.assertEqual(r["totais"]["fixos"] + r["totais"]["avulsos"] + r["totais"]["decimo"], 0)

    def test_sem_cobranca_nos_meses_vazios(self):
        from . import historico
        historico.importar(self.ler(), {0: {"cliente": self.c.pk, "meses": "nada"}})
        self.assertFalse(Cobranca.objects.filter(status=Cobranca.ABERTA).exists())

    def test_baixa_em_honorario_que_ja_existia(self):
        from . import historico
        Cobranca.objects.create(cliente=self.c, competencia=date(2026, 1, 1), descricao="Jan", valor=Decimal("900"),
                                vencimento=date(2026, 2, 2))
        historico.importar(self.ler(), {0: {"cliente": self.c.pk, "meses": "nada"}})
        jan = Cobranca.objects.get(cliente=self.c, competencia=date(2026, 1, 1), tipo="MENSAL")
        self.assertEqual((jan.status, jan.data_pagamento), (Cobranca.PAGA, date(2026, 3, 19)))

    def test_tela(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from . import historico
        self.client.force_login(get_user_model().objects.create_user("adm", password="x", is_staff=True))
        with mock.patch.object(historico, "_texto_pdf", return_value=TEXTO_DETALHADO):
            r = self.client.post("/cobrancas/importar-historico/",
                                 {"arquivo": SimpleUploadedFile("r.pdf", b"%PDF-1.4 teste", "application/pdf")})
            self.assertContains(r, "Prévia")
            self.assertContains(r, "02/2026")
            self.assertFalse(Cobranca.objects.exists())
            r = self.client.post("/cobrancas/importar-historico/", {"acao": "confirmar", "cliente_0": self.c.pk,
                                                                     "meses_0": "nada", "dezembro_0": "1"})
            self.assertContains(r, "Importação concluída")
        self.assertTrue(Cobranca.objects.filter(cliente=self.c, competencia=date(2026, 12, 1)).exists())


class AsaasTestarTest(TestCase):
    @override_settings(ASAAS_AMBIENTE="producao")
    @mock.patch.dict("os.environ", {"ASAAS_API_KEY_WILLIAM": "chave-teste"})
    def test_testar_conexao(self):
        from .models import ContaRecebimento
        u = get_user_model().objects.create_superuser("adm", "a@a.com", "senha-muito-forte-1")
        self.client.force_login(u)
        conta = ContaRecebimento.objects.create(nome="William", nome_titular="William", asaas_variavel="ASAAS_API_KEY_WILLIAM")
        resp = mock.Mock(status_code=200, content=b"{}")
        resp.json.return_value = {"totalCount": 3, "data": []}
        with mock.patch("cobranca.asaas.requests.request", return_value=resp) as req:
            r = self.client.post(f"/configuracoes/contas/{conta.pk}/", {"testar_asaas": "1"}, follow=True)
        self.assertContains(r, "Conexão OK com o Asaas em produção: 3 cliente(s)")
        self.assertEqual(req.call_args.kwargs["headers"]["access_token"], "chave-teste")
        self.assertTrue(req.call_args.args[1].startswith("https://api.asaas.com/v3/customers"))
        recusa = mock.Mock(status_code=401, content=b"x", text="x")
        recusa.json.return_value = {"errors": [{"description": "Chave inválida"}]}
        with mock.patch("cobranca.asaas.requests.request", return_value=recusa):
            r = self.client.post(f"/configuracoes/contas/{conta.pk}/", {"testar_asaas": "1"}, follow=True)
        self.assertContains(r, "Asaas recusou (401): Chave inválida")
