"""Testes do importador Domínio — só dados sintéticos em pasta temporária."""
import json
import os
import tempfile
from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from cadastros.models import Fornecedor, Produto
from cobranca.importador_dominio import executar
from cobranca.models import Cliente, Cobranca, Contrato, HistoricoReajuste

# CNPJs/CPF sintéticos com DV válido (vetores conhecidos dos testes de validador)
CNPJ_A = "11222333000181"
CPF_A = "52998224725"


def _cnpj(base12):
    """Completa os DVs de uma base de 12 dígitos (para gerar sintéticos)."""
    def dv(digitos, pesos):
        resto = sum(int(d) * p for d, p in zip(digitos, pesos)) % 11
        return "0" if resto < 2 else str(11 - resto)
    d1 = dv(base12, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])
    return base12 + d1 + dv(base12 + d1, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])


class ImportadorDominioTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        usuario = get_user_model()
        cls.william = usuario.objects.create_user(
            "william", first_name="William", last_name="França da Silveira")
        cls.washington = usuario.objects.create_user(
            "washington", first_name="Washington", last_name="Luiz Rosa da Silveira")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self._escrever("geempre", [
            {"codi_emp": 10, "razao_emp": "Alfa Comercio LTDA", "nome_emp": "ALFA",
             "apel_emp": "Alfa", "cgce_emp": CNPJ_A, "stat_emp": "A", "codi_con": 1,
             "ende_emp": "Rua Um", "nume_emp": "100", "bair_emp": "Centro",
             "cida_emp": "São Paulo", "esta_emp": "SP", "cepe_emp": "01001000",
             "email_emp": "alfa@exemplo.com", "dddf_emp": "11", "fone_emp": "999990000",
             "iest_emp": "123456789", "imun_emp": "98765", "rleg_emp": "Contato Alfa",
             "dtinicio_emp": "2020-01-15"},
            {"codi_emp": 11, "razao_emp": "Beta Servicos LTDA", "cgce_emp": _cnpj("223334440001"),
             "stat_emp": "I", "codi_con": 2, "dtinicio_emp": "2019-05-01"},
            {"codi_emp": 12, "razao_emp": "Gama Pessoa Fisica", "cgce_emp": CPF_A,
             "stat_emp": "A", "codi_con": 99},
            {"codi_emp": 13, "razao_emp": "Sem Documento LTDA", "cgce_emp": "",
             "stat_emp": "A", "codi_con": 1},
            {"codi_emp": 14, "razao_emp": "DV Errado LTDA", "cgce_emp": "11222333000182",
             "stat_emp": "A", "codi_con": 1},
            {"codi_emp": 199, "razao_emp": "Escritorio Contabil", "cgce_emp": _cnpj("334445550001"),
             "stat_emp": "A", "codi_con": 1},
            {"codi_emp": 9991, "razao_emp": "Empresa Modelo", "cgce_emp": _cnpj("445556660001"),
             "stat_emp": "A", "codi_con": 1},
        ])
        self._escrever("GeContador", [
            {"codi_con": 1, "nome_con": "William França da Silveira"},
            {"codi_con": 2, "nome_con": "Washington Luiz Rosa da Silveira"},
        ])
        self._escrever("HRCLIENTE", [
            {"CODI_EMP": 199, "I_CLIENTE": 10}, {"CODI_EMP": 199, "I_CLIENTE": 11},
        ])
        self._escrever("HRCONTRATO", [
            {"CODI_EMP": 199, "I_CONTRATO": 1, "I_CLIENTE": 10, "DESCRICAO": "Honorários mensais",
             "VALOR_CONTRATO": "500.00", "DIA_VENCIMENTO": 10, "DATA_INICIO": "2025-01-01",
             "DEFINIR_TERMINO": "N", "ADICIONAL_ANUAL": "S", "MESES_FATURAR_ADICIONAL": "11"},
            {"CODI_EMP": 199, "I_CONTRATO": 2, "I_CLIENTE": 11, "VALOR_CONTRATO": "1.00",
             "DIA_VENCIMENTO": 0, "DATA_INICIO": "2025-02-01", "DEFINIR_TERMINO": "N",
             "ADICIONAL_ANUAL": "N"},
        ])
        self._escrever("HREVENTO", [
            {"CODI_EMP": 199, "I_EVENTO": 1, "DESCRICAO": "Honorários"},
            {"CODI_EMP": 199, "I_EVENTO": 26, "DESCRICAO": "13º Honorário"},
            {"CODI_EMP": 199, "I_EVENTO": 7, "DESCRICAO": "Serviço avulso teste"},
        ])
        self._escrever("HRFATURAMENTO", [
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_CLIENTE": 10, "COMPETENCIA": "2025-11-01"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 101, "I_CLIENTE": 10, "COMPETENCIA": "2025-12-01"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 102, "I_CLIENTE": 12, "COMPETENCIA": "2025-12-01"},
        ])
        self._escrever("HRFATURAMENTO_PARCELA", [
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1,
             "VENCIMENTO": "2025-11-10", "VALOR": "1000.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 101, "I_PARCELA": 1,
             "VENCIMENTO": "2025-12-10", "VALOR": "500.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 102, "I_PARCELA": 1,
             "VENCIMENTO": "2025-12-15", "VALOR": "200.00"},
        ])
        self._escrever("HRFATURAMENTO_PARCELA_ITEM", [
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1, "I_EVENTO": 1, "VALOR": "500.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1, "I_EVENTO": 26, "VALOR": "500.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 101, "I_PARCELA": 1, "I_EVENTO": 1, "VALOR": "500.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 102, "I_PARCELA": 1, "I_EVENTO": 7, "VALOR": "200.00"},
        ])
        self._escrever("HRRECEBIMENTO", [
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1, "I_RECEBIMENTO": 1,
             "DATA_RECEBIMENTO": "2025-11-12", "VALOR_RECEBIDO": "1000.00"},
        ])
        self._escrever("HRRECEBIMENTO_ITEM", [
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1, "I_RECEBIMENTO": 1,
             "I_EVENTO": 1, "VALOR_RECEBIDO": "500.00"},
            {"CODI_EMP": 199, "I_FATURAMENTO": 100, "I_PARCELA": 1, "I_RECEBIMENTO": 1,
             "I_EVENTO": 26, "VALOR_RECEBIDO": "500.00"},
        ])
        self._escrever("HRREAJUSTE_CONTRATO", [
            {"CODI_EMP": 199, "I_CONTRATO": 1, "DATA_REAJUSTE": "2026-01-01",
             "VALOR_ANTERIOR_REAJUSTE": "450.00", "VALOR_NOVO_CONTRATO": "500.00"},
        ])
        self._escrever("HRLANCAMENTO_RECEBER", [
            # FIXO='S' é evento adicional: não substitui o contrato de R$ 1
            {"CODI_EMP": 199, "I_CLIENTE": 11, "I_CONTRATO": 2, "I_EVENTO": 4,
             "FIXO": "S", "VALOR": "200.00"},
            {"CODI_EMP": 199, "I_CLIENTE": 10, "I_CONTRATO": 1, "I_EVENTO": 1,
             "FIXO": "N", "VALOR": "500.00"},
        ])
        self._escrever("effornece", [
            {"codi_emp": 10, "codi_for": 1, "nome_for": "Fornecedor Alfa LTDA",
             "cgce_for": _cnpj("556667770001"), "insc_for": "111", "cida_for": "São Paulo",
             "sigl_est": "SP", "codi_cta": 1234},
            {"codi_emp": 10, "codi_for": 2, "nome_for": "Fornecedor Sem Doc", "cgce_for": ""},
            {"codi_emp": 10, "codi_for": 3, "nome_for": "fornecedor sem doc", "cgce_for": ""},
            {"codi_emp": 9991, "codi_for": 1, "nome_for": "Fornecedor Modelo",
             "cgce_for": _cnpj("667778880001")},
            {"codi_emp": 777, "codi_for": 1, "nome_for": "Fornecedor Orfao",
             "cgce_for": _cnpj("778889990001")},
        ])
        self._escrever("efprodutos", [
            {"codi_emp": 10, "codi_pdi": 55, "desc_pdi": "Produto Alfa", "unid_pdi": "UN",
             "cncm_pdi": "12345678", "cst_pdi": "00", "aicms_pdi": "18.00", "aipi_pdi": "5.00"},
            {"codi_emp": 199, "codi_pdi": 1, "desc_pdi": "Produto Escritorio"},
        ])
        self._escrever("efclientes", [
            {"codi_emp": 10, "codi_cli": 1, "nome_cli": "Cliente do Cliente"},
            {"codi_emp": 10, "codi_cli": 2, "nome_cli": "Outro Cliente do Cliente"},
        ])

    def _escrever(self, tabela, linhas):
        with open(os.path.join(self.dir, tabela + ".jsonl"), "w", encoding="utf-8") as fh:
            for linha in linhas:
                fh.write(json.dumps(linha, ensure_ascii=False) + "\n")

    def test_simular_nao_grava(self):
        rel = executar(["clientes", "honorarios", "cadastros"], self.dir, simular=True)
        self.assertEqual(rel["clientes"].contadores["clientes_criados"], 4)
        self.assertEqual(Cliente.objects.count(), 0)
        self.assertEqual(Contrato.objects.count(), 0)
        self.assertEqual(Cobranca.objects.count(), 0)
        self.assertEqual(Fornecedor.objects.count(), 0)
        self.assertEqual(Produto.objects.count(), 0)

    def test_clientes(self):
        rel = executar(["clientes"], self.dir)["clientes"]
        self.assertEqual(rel.contadores["clientes_criados"], 4)
        self.assertEqual(rel.contadores["excluidas_empresas_modelo"], 1)
        self.assertEqual(rel.contadores["excluido_escritorio"], 1)
        self.assertEqual(rel.contadores["inativas"], 1)
        self.assertEqual(rel.contadores["clientes_reais_sem_cadastro_honorarios"], 3)
        self.assertEqual(rel.erros["documento_vazio_ou_invalido_nao_importado"], 1)
        self.assertEqual(rel.contadores["documento_dv_invalido_importado_como_na_origem"], 1)
        alfa = Cliente.objects.get(codigo=10)
        self.assertTrue(alfa.ativo)
        self.assertEqual(alfa.regime, "OUTRO")
        self.assertEqual(alfa.responsavel, self.william)
        self.assertEqual(alfa.email, "alfa@exemplo.com")
        self.assertEqual(alfa.perfil_fiscal.data_inicio_atividade.isoformat(), "2020-01-15")
        beta = Cliente.objects.get(codigo=11)
        self.assertFalse(beta.ativo)  # inativa entra inativa
        self.assertEqual(beta.responsavel, self.washington)
        gama = Cliente.objects.get(codigo=12)
        self.assertIsNone(gama.responsavel)  # contador 99 não casa com usuário
        self.assertFalse(Cliente.objects.filter(codigo__in=[199, 9991, 13]).exists())

    def test_honorarios_e_cadastros(self):
        executar(["clientes"], self.dir)
        rel = executar(["honorarios"], self.dir)["honorarios"]
        self.assertEqual(rel.contadores["contratos_criados"], 2)
        self.assertEqual(rel.contadores["contratos_valor_simbolico_1_real"], 1)
        self.assertEqual(rel.contadores["contratos_dia_vencimento_invalido_usado_10"], 1)
        self.assertEqual(rel.contadores["clientes_honorarios_sem_contrato"], 0)
        self.assertEqual(rel.contadores["cobrancas_criadas"], 4)
        self.assertEqual(rel.contadores["cobrancas_pagas"], 2)
        self.assertEqual(rel.contadores["cobrancas_abertas"], 2)
        self.assertEqual(rel.contadores["lancamentos_receber_fixo_s_nao_importados"], 1)
        self.assertEqual(
            rel.contadores["lancamentos_receber_fixo_s_soma_reais_inteiros"], 200)
        simbolico = Contrato.objects.get(origem_ref="DOMINIO:HRCONTRATO:2")
        self.assertEqual(simbolico.valor_mensal, Decimal("1.00"))  # FIXO não vira valor
        contrato = Contrato.objects.get(origem_ref="DOMINIO:HRCONTRATO:1")
        self.assertEqual(contrato.valor_mensal, Decimal("500.00"))
        self.assertTrue(contrato.cobra_13)
        self.assertEqual(contrato.mes_13, 11)
        self.assertEqual(HistoricoReajuste.objects.filter(contrato=contrato).count(), 1)
        mensal = Cobranca.objects.get(origem_ref="DOMINIO:HRITEM:100:1:1:1")
        self.assertEqual((mensal.tipo, mensal.status), ("MENSAL", Cobranca.PAGA))
        self.assertEqual(mensal.valor_pago, Decimal("500.00"))
        self.assertEqual(mensal.data_pagamento.isoformat(), "2025-11-12")
        decimo = Cobranca.objects.get(origem_ref="DOMINIO:HRITEM:100:1:26:1")
        self.assertEqual(decimo.tipo, "13")
        aberta = Cobranca.objects.get(origem_ref="DOMINIO:HRITEM:101:1:1:1")
        self.assertEqual(aberta.status, Cobranca.ABERTA)
        avulso = Cobranca.objects.get(origem_ref="DOMINIO:HRITEM:102:1:7:1")
        self.assertEqual(avulso.tipo, "AVULSO")
        self.assertIsNone(avulso.contrato)  # cliente sem contrato: nada inventado

        rel = executar(["cadastros"], self.dir)["cadastros"]
        self.assertEqual(rel.contadores["fornecedores_criados"], 2)
        self.assertEqual(rel.contadores["fornecedores_existentes"], 1)  # sem doc, mesmo nome
        self.assertEqual(rel.contadores["fornecedores_excluidos_modelo_ou_escritorio"], 1)
        self.assertEqual(rel.contadores["fornecedores_sem_cliente_importado"], 1)
        self.assertEqual(rel.contadores["produtos_criados"], 1)
        self.assertEqual(rel.contadores["clientes_dos_clientes_arquivados_sem_model_destino"], 2)
        alfa = Cliente.objects.get(codigo=10)
        self.assertEqual(Fornecedor.objects.filter(cliente=alfa, origem="DOMINIO").count(), 2)
        produto = Produto.objects.get(cliente=alfa, codigo="55")
        self.assertEqual(produto.ncm, "12345678")
        self.assertEqual(produto.aliquota_icms, Decimal("18.00"))

    def test_reimportar_zero_duplicados(self):
        executar(["clientes", "honorarios", "cadastros"], self.dir)
        contagens = (Cliente.objects.count(), Contrato.objects.count(), Cobranca.objects.count(),
                     Fornecedor.objects.count(), Produto.objects.count(),
                     HistoricoReajuste.objects.count())
        rel = executar(["clientes", "honorarios", "cadastros"], self.dir)
        self.assertEqual(rel["clientes"].contadores["clientes_criados"], 0)
        self.assertEqual(rel["honorarios"].contadores["contratos_criados"], 0)
        self.assertEqual(rel["honorarios"].contadores["cobrancas_criadas"], 0)
        self.assertEqual(rel["cadastros"].contadores["fornecedores_criados"], 0)
        self.assertEqual(rel["cadastros"].contadores["produtos_criados"], 0)
        self.assertEqual(contagens, (Cliente.objects.count(), Contrato.objects.count(),
                                     Cobranca.objects.count(), Fornecedor.objects.count(),
                                     Produto.objects.count(), HistoricoReajuste.objects.count()))

    def test_mescla_preserva_contratos_e_corta_periodo(self):
        executar(["clientes"], self.dir)
        alfa = Cliente.objects.get(codigo=10)
        antigo = Contrato.objects.create(
            cliente=alfa, valor_mensal=Decimal("999.00"),
            data_inicio=date(2024, 1, 1))
        Contrato.objects.create(
            cliente=alfa, valor_mensal=Decimal("111.00"),
            data_inicio=date(2025, 6, 1))
        opcoes = {"preservar_contratos": True,
                  "honorarios_ate": date(2025, 11, 1)}
        rel = executar(["honorarios"], self.dir, opcoes=opcoes)["honorarios"]
        # nenhum contrato/reajuste do Domínio; existentes intactos
        self.assertEqual(Contrato.objects.count(), 2)
        self.assertFalse(Contrato.objects.exclude(origem_ref="").exists())
        self.assertEqual(HistoricoReajuste.objects.count(), 0)
        antigo.refresh_from_db()
        self.assertEqual(antigo.valor_mensal, Decimal("999.00"))
        self.assertEqual(rel.contadores["contratos_dominio_nao_importados_preservar"], 2)
        self.assertEqual(rel.contadores["reajustes_dominio_nao_importados_preservar"], 1)
        self.assertEqual(rel.contadores["clientes_com_varios_contratos_ativos"], 1)
        # corte: só nov/2025 entra (mensal + 13º); dez/2025 fica fora
        self.assertEqual(rel.contadores["cobrancas_criadas"], 2)
        self.assertEqual(rel.contadores["cobrancas_fora_do_periodo_honorarios_ate"], 2)
        self.assertEqual(rel.contadores["cobrancas_ligadas_contrato_existente"], 2)
        for cobranca in Cobranca.objects.all():
            self.assertEqual(cobranca.contrato, antigo)  # mais antigo
            self.assertEqual(cobranca.competencia, date(2025, 11, 1))
        # idempotência da mescla
        rel = executar(["honorarios"], self.dir, opcoes=opcoes)["honorarios"]
        self.assertEqual(rel.contadores["cobrancas_criadas"], 0)
        self.assertEqual(rel.contadores["cobrancas_existentes"], 2)
        self.assertEqual(Cobranca.objects.count(), 2)
        self.assertEqual(Contrato.objects.count(), 2)

    def test_mescla_sem_contrato_existente(self):
        executar(["clientes"], self.dir)
        rel = executar(["honorarios"], self.dir,
                       opcoes={"preservar_contratos": True})["honorarios"]
        self.assertEqual(Contrato.objects.count(), 0)
        self.assertEqual(rel.contadores["cobrancas_criadas"], 4)
        self.assertEqual(rel.contadores["cobrancas_sem_contrato_existente"], 3)
        self.assertTrue(all(c.contrato is None for c in Cobranca.objects.all()))

    def test_command_mescla_e_periodo_invalido(self):
        from django.core.management.base import CommandError
        saida = StringIO()
        call_command("importar_dominio", "--simular", "--etapa", "honorarios",
                     "--preservar-contratos", "--honorarios-ate", "2025-11",
                     "--dir", self.dir, stdout=saida)
        self.assertIn("contratos_dominio_nao_importados_preservar: 2",
                      saida.getvalue())
        with self.assertRaises(CommandError):
            call_command("importar_dominio", "--honorarios-ate", "2025-13",
                         "--dir", self.dir, stdout=StringIO())

    def test_command_simular(self):
        saida = StringIO()
        call_command("importar_dominio", "--simular", "--etapa", "clientes",
                     "--dir", self.dir, stdout=saida)
        self.assertIn("SIMULAÇÃO", saida.getvalue())
        self.assertIn("clientes_criados: 4", saida.getvalue())
        self.assertEqual(Cliente.objects.count(), 0)

    def test_arquivo_ausente_nao_quebra(self):
        vazio = tempfile.TemporaryDirectory()
        self.addCleanup(vazio.cleanup)
        rel = executar(["clientes", "honorarios", "cadastros"], vazio.name)
        self.assertEqual(rel["clientes"].erros["geempre_ausente_etapa_clientes_nao_executada"], 1)
        self.assertEqual(rel["honorarios"].contadores["historico_cobrancas_nao_importado_arquivo_ausente"], 1)
        self.assertEqual(Cliente.objects.count(), 0)
