"""Testes das etapas contábil/folha/fiscal do importador Domínio (frente C).

Só dados sintéticos em pasta temporária: simular não grava, importar
grava, reimportar cria 0, lançamento divergente é barrado e
empresa-modelo/escritório ficam fora.
"""
import json
import os
import tempfile
from decimal import Decimal

from django.test import TestCase

from cobranca.importador_dominio import executar
from cobranca.models import Cliente
from contabil.models import Conta, HistoricoPadrao, Lancamento, Partida
from fiscal.models import Apuracao, PerfilFiscal, ReceitaMensal
from folha.models import Dependente, Empregado, Ferias, Folha, Holerite


class EtapasCTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        self.cliente = Cliente.objects.create(
            codigo=10, nome="Alfa Comercio LTDA", documento="11222333000181",
            regime="OUTRO")
        self._contabil()
        self._folha()
        self._fiscal()

    def _escrever(self, tabela, linhas):
        with open(os.path.join(self.dir, tabela + ".jsonl"), "w",
                  encoding="utf-8") as fh:
            for linha in linhas:
                fh.write(json.dumps(linha) + "\n")

    def _contabil(self):
        self._escrever("ctcontas", [
            {"codi_emp": 10, "codi_cta": 5, "clas_cta": "11101010001",
             "nome_cta": "Caixa geral", "tipo_cta": "A", "SITUACAO_CTA": "A"},
            {"codi_emp": 10, "codi_cta": 100, "clas_cta": "31101010001",
             "nome_cta": "Receita de vendas", "tipo_cta": "A", "SITUACAO_CTA": "A"},
            {"codi_emp": 10, "codi_cta": 1, "clas_cta": "10000000000",
             "nome_cta": "ATIVO", "tipo_cta": "S", "SITUACAO_CTA": "A"},
            # classificação duplicada: as duas entram com sufixo
            {"codi_emp": 10, "codi_cta": 200, "clas_cta": "41101010001",
             "nome_cta": "Despesas diversas", "tipo_cta": "A", "SITUACAO_CTA": "I"},
            {"codi_emp": 10, "codi_cta": 201, "clas_cta": "41101010001",
             "nome_cta": "Despesas diversas filial", "tipo_cta": "A",
             "SITUACAO_CTA": "A"},
            {"codi_emp": 9999, "codi_cta": 5, "clas_cta": "11101010001",
             "nome_cta": "Caixa modelo", "tipo_cta": "A", "SITUACAO_CTA": "A"},
            {"codi_emp": 199, "codi_cta": 5, "clas_cta": "11101010001",
             "nome_cta": "Caixa escritorio", "tipo_cta": "A", "SITUACAO_CTA": "A"},
        ])
        self._escrever("cthispad", [
            {"codi_emp": 10, "codi_his": 1, "desc_his": "Venda a vista"},
            {"codi_emp": 9999, "codi_his": 1, "desc_his": "Modelo"},
        ])
        self._escrever("ctlancto", [
            {"codi_emp": 10, "nume_lan": 1, "data_lan": "2025-01-10",
             "vlor_lan": "1000.00", "cdeb_lan": 5, "ccre_lan": 100,
             "codi_his": 1, "chis_lan": "Venda a vista", "ndoc_lan": "NF 1"},
            # divergente: valor não positivo
            {"codi_emp": 10, "nume_lan": 2, "data_lan": "2025-01-11",
             "vlor_lan": "-50.00", "cdeb_lan": 5, "ccre_lan": 100,
             "codi_his": 1, "chis_lan": "Estorno lancado errado"},
            # divergente: mesma conta no débito e no crédito
            {"codi_emp": 10, "nume_lan": 3, "data_lan": "2025-01-12",
             "vlor_lan": "10.00", "cdeb_lan": 5, "ccre_lan": 5,
             "codi_his": 1, "chis_lan": "Mesma conta"},
            # conta ausente no plano
            {"codi_emp": 10, "nume_lan": 4, "data_lan": "2025-01-13",
             "vlor_lan": "10.00", "cdeb_lan": 777, "ccre_lan": 100,
             "codi_his": 1, "chis_lan": "Conta ausente"},
            # composto (mesmo lote): 1 débito x 2 créditos
            {"codi_emp": 10, "nume_lan": 10, "codi_lote": 900,
             "data_lan": "2025-01-20", "vlor_lan": "600.00",
             "cdeb_lan": 5, "ccre_lan": 0, "codi_his": 1,
             "chis_lan": "Recebimento composto", "ndoc_lan": "NF 9"},
            {"codi_emp": 10, "nume_lan": 11, "codi_lote": 900,
             "data_lan": "2025-01-20", "vlor_lan": "400.00",
             "cdeb_lan": 0, "ccre_lan": 100, "codi_his": 1,
             "chis_lan": "Recebimento composto", "ndoc_lan": "NF 9"},
            {"codi_emp": 10, "nume_lan": 12, "codi_lote": 900,
             "data_lan": "2025-01-20", "vlor_lan": "200.00",
             "cdeb_lan": 0, "ccre_lan": 200, "codi_his": 1,
             "chis_lan": "Recebimento composto", "ndoc_lan": "NF 9"},
            # composto desbalanceado: barrado inteiro
            {"codi_emp": 10, "nume_lan": 20, "codi_lote": 901,
             "data_lan": "2025-01-21", "vlor_lan": "100.00",
             "cdeb_lan": 5, "ccre_lan": 0, "codi_his": 1,
             "chis_lan": "Desbalanceado"},
            {"codi_emp": 10, "nume_lan": 21, "codi_lote": 901,
             "data_lan": "2025-01-21", "vlor_lan": "90.00",
             "cdeb_lan": 0, "ccre_lan": 100, "codi_his": 1,
             "chis_lan": "Desbalanceado"},
            {"codi_emp": 9999, "nume_lan": 1, "data_lan": "2025-01-10",
             "vlor_lan": "1.00", "cdeb_lan": 5, "ccre_lan": 100,
             "codi_his": 1, "chis_lan": "Modelo"},
            {"codi_emp": 199, "nume_lan": 1, "data_lan": "2025-01-10",
             "vlor_lan": "1.00", "cdeb_lan": 5, "ccre_lan": 100,
             "codi_his": 1, "chis_lan": "Escritorio"},
        ])

    def _folha(self):
        self._escrever("foempregados", [
            {"codi_emp": 10, "i_empregados": 1, "nome": "Maria Sintetica",
             "cpf": "52998224725", "pis": "12345678901",
             "admissao": "2024-02-01", "salario": "3000.00", "matricula": 7,
             "categoria": 1, "tipo_contrib": "X", "horas_mes": 220,
             "data_nascimento": "1990-05-01"},
            {"codi_emp": 10, "i_empregados": 2, "nome": "Socio Sintetico",
             "cpf": "11144477735", "admissao": "2020-01-01",
             "salario": "5000.00", "matricula": None, "categoria": 1,
             "tipo_contrib": "E", "CATEGORIA_ESOCIAL": 723, "horas_mes": 220},
            {"codi_emp": 9999, "i_empregados": 1, "nome": "Modelo",
             "cpf": "52998224725", "admissao": "2024-01-01",
             "salario": "1000.00", "matricula": 1},
            {"codi_emp": 199, "i_empregados": 1, "nome": "Escritorio",
             "cpf": "52998224725", "admissao": "2024-01-01",
             "salario": "1000.00", "matricula": 1},
        ])
        self._escrever("fofilhos", [
            {"codi_emp": 10, "i_empregados": 1, "i_filhos": 1,
             "nome": "Filho Sintetico", "data_nascto": "2018-03-01",
             "filho": "S", "dependente": "S", "CPF": "39053344705"},
        ])
        self._escrever("foeventos", [
            {"codi_emp": 9999, "i_eventos": 1, "nome": "Salario base",
             "prov_desc": "P"},
            {"codi_emp": 9999, "i_eventos": 901, "nome": "INSS",
             "prov_desc": "D"},
        ])
        self._escrever("fomovtoserv", [
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-01-31",
             "tipo_proces": 11, "i_eventos": 1, "valor_inf": "30",
             "valor_cal": "3000.00", "prov_desc": "P"},
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-01-31",
             "tipo_proces": 11, "i_eventos": 901, "valor_inf": "9",
             "valor_cal": "270.00", "prov_desc": "D"},
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-01-15",
             "tipo_proces": 41, "i_eventos": 1, "valor_inf": "0",
             "valor_cal": "1200.00", "prov_desc": "P"},
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-11-30",
             "tipo_proces": 51, "i_eventos": 1, "valor_inf": "0",
             "valor_cal": "1500.00", "prov_desc": "P"},
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-12-20",
             "tipo_proces": 52, "i_eventos": 1, "valor_inf": "0",
             "valor_cal": "1500.00", "prov_desc": "P"},
            # férias (60): sem Folha correspondente, arquivado
            {"codi_emp": 10, "i_empregados": 1, "data": "2025-03-31",
             "tipo_proces": 60, "i_eventos": 1, "valor_inf": "30",
             "valor_cal": "3000.00", "prov_desc": "P"},
        ])
        self._escrever("FOFERIAS_GOZO", [
            {"CODI_EMP": 10, "I_EMPREGADOS": 1,
             "INICIO_AQUISITIVO": "2024-02-01", "FIM_AQUISITIVO": "2025-01-31",
             "GOZO_INICIO": "2025-03-01", "GOZO_FIM": "2025-03-20",
             "ABONO_INICIO": "2025-03-21", "ABONO_FIM": "2025-03-30",
             "PAGA_AD13": "N", "DATA_PAGTO": "2025-02-27"},
        ])
        self._escrever("forescisoes", [
            {"codi_emp": 10, "i_empregados": 2, "demissao": "2025-06-30",
             "motivo": 1, "proventos": "100.00", "descontos": "0.00"},
        ])

    def _fiscal(self):
        self._escrever("efsdoimp_simples_nacional", [
            {"codi_emp": 10, "codi_imp": 1, "data_sim": "2025-01-31",
             "anexo": 1, "basen": "10000.00", "bases": "2000.00",
             "basee": "0.00", "virpj": "66.00", "vcsll": "42.00",
             "vpis": "33.00", "vcofins": "152.00", "vinss": "475.00",
             "vipi": "0.00", "vicms": "408.00", "viss": "0.00"},
            # anexo=0 totalizador da mesma competência: não duplica
            {"codi_emp": 10, "codi_imp": 44, "data_sim": "2025-01-31",
             "anexo": 0, "basen": "12000.00", "virpj": "66.00"},
            {"codi_emp": 9999, "codi_imp": 1, "data_sim": "2025-01-31",
             "anexo": 1, "basen": "1.00"},
            {"codi_emp": 199, "codi_imp": 1, "data_sim": "2025-01-31",
             "anexo": 1, "basen": "1.00"},
        ])
        self._escrever("efsaidas", [
            {"codi_emp": 10, "codi_sai": 1, "dsai_sai": "2025-01-10",
             "vcon_sai": "1000.00", "chave_nfe_sai": "1" * 44,
             "cancelada_sai": "N"},
        ])

    def test_contabil_simular_nao_grava_e_importar_e_reimportar(self):
        rel = executar(["contabil"], self.dir, simular=True)["contabil"]
        self.assertEqual(Conta.objects.count(), 0)
        self.assertEqual(Lancamento.objects.count(), 0)
        self.assertEqual(rel.contadores["contas_criadas"], 5)
        self.assertEqual(rel.contadores["lancamentos_criados"], 2)

        rel = executar(["contabil"], self.dir)["contabil"]
        self.assertEqual(Conta.objects.filter(cliente=self.cliente).count(), 5)
        caixa = Conta.objects.get(cliente=self.cliente, reduzido=5)
        self.assertEqual((caixa.natureza, caixa.papel, caixa.sintetica),
                         ("01", "CAIXA", False))
        self.assertEqual(Conta.objects.filter(
            cliente=self.cliente, codigo__startswith="41101010001-").count(), 2)
        self.assertEqual(HistoricoPadrao.objects.filter(
            cliente=self.cliente).count(), 1)
        lanc = Lancamento.objects.get(cliente=self.cliente, numero=1)
        self.assertEqual(lanc.origem_ref, "DOMINIO:CTLANCTO:10:1")
        partidas = list(Partida.objects.filter(lancamento=lanc))
        self.assertEqual({p.tipo for p in partidas}, {"D", "C"})
        self.assertEqual(sum(p.valor for p in partidas if p.tipo == "D"),
                         Decimal("1000.00"))
        composto = Lancamento.objects.get(
            cliente=self.cliente, origem_ref="DOMINIO:CTLANCTO:10:L900")
        partidas_comp = list(Partida.objects.filter(lancamento=composto))
        self.assertEqual(len(partidas_comp), 3)
        self.assertEqual(sum(p.valor for p in partidas_comp if p.tipo == "D"),
                         Decimal("600.00"))
        self.assertEqual(sum(p.valor for p in partidas_comp if p.tipo == "C"),
                         Decimal("600.00"))
        self.assertEqual(rel.contadores["lancamentos_compostos_criados"], 1)
        self.assertEqual(rel.erros["lancamento_divergente_desbalanceado"], 1)
        # divergentes barrados e modelo/escritório fora
        self.assertEqual(rel.erros["lancamento_divergente_valor_nao_positivo"], 1)
        self.assertEqual(rel.erros["lancamento_divergente_mesma_conta_debito_credito"], 1)
        self.assertEqual(rel.erros["lancamento_conta_ausente_ou_conflitante"], 1)
        self.assertEqual(rel.contadores["contas_excluidos_modelo_ou_escritorio"], 2)
        self.assertEqual(rel.contadores["lancamentos_excluidos_modelo_ou_escritorio"], 2)

        rel = executar(["contabil"], self.dir)["contabil"]
        self.assertEqual(rel.contadores["contas_criadas"], 0)
        self.assertEqual(rel.contadores["lancamentos_criados"], 0)
        self.assertEqual(Lancamento.objects.count(), 2)

    def test_folha_simular_importar_reimportar(self):
        rel = executar(["folha"], self.dir, simular=True)["folha"]
        self.assertEqual(Empregado.objects.count(), 0)
        self.assertEqual(rel.contadores["empregados_criados"], 2)

        rel = executar(["folha"], self.dir)["folha"]
        maria = Empregado.objects.get(cliente=self.cliente, matricula=7)
        socio = Empregado.objects.get(cliente=self.cliente, matricula=2)
        self.assertEqual(maria.tipo, "EMPREGADO")
        self.assertEqual(socio.tipo, "PROLABORE")  # fallback matricula=i_empregados
        self.assertFalse(socio.ativo)              # demissão de forescisoes
        self.assertEqual(Dependente.objects.filter(empregado=maria).count(), 1)
        folha = Folha.objects.get(cliente=self.cliente, tipo="MENSAL")
        holerite = Holerite.objects.get(folha=folha, empregado=maria)
        self.assertEqual(holerite.proventos, Decimal("3000.00"))
        self.assertEqual(holerite.itens[0]["descricao"], "Salario base")
        self.assertEqual(set(Folha.objects.values_list("tipo", flat=True)),
                         {"MENSAL", "ADIANTAMENTO", "DECIMO1", "DECIMO2"})
        self.assertEqual(holerite.liquido, Decimal("2730.00"))
        self.assertEqual(rel.contadores[
            "movimento_arquivado_tipo_proces_sem_folha_correspondente"], 1)
        ferias = Ferias.objects.get(empregado=maria)
        self.assertEqual((ferias.dias, ferias.abono_dias), (20, 10))
        self.cliente.refresh_from_db()
        self.assertTrue(self.cliente.tem_funcionarios)
        self.assertEqual(rel.contadores["empregados_excluidos_modelo_ou_escritorio"], 2)

        rel = executar(["folha"], self.dir)["folha"]
        self.assertEqual(rel.contadores["empregados_criados"], 0)
        self.assertEqual(rel.contadores["holerites_criados"], 0)
        self.assertEqual(Empregado.objects.count(), 2)
        self.assertEqual(Holerite.objects.count(), 4)

    def test_fiscal_simular_importar_reimportar(self):
        rel = executar(["fiscal"], self.dir, simular=True)["fiscal"]
        self.assertEqual(ReceitaMensal.objects.count(), 0)
        self.assertEqual(rel.contadores["receitas_mensais_criadas"], 1)

        rel = executar(["fiscal"], self.dir)["fiscal"]
        receita = ReceitaMensal.objects.get(cliente=self.cliente)
        self.assertEqual((receita.tipo, receita.valor, receita.origem),
                         ("SN_I", Decimal("12000.00"), "DOMINIO"))
        apuracao = Apuracao.objects.get(cliente=self.cliente, tipo="SIMPLES")
        self.assertEqual(apuracao.total, Decimal("1176.00"))
        self.assertEqual(apuracao.memoria["origem"], "DOMINIO")
        self.assertTrue(PerfilFiscal.objects.filter(cliente=self.cliente).exists())
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.regime, "OUTRO")  # regime não inventado
        self.assertEqual(rel.contadores["notas_saida_arquivadas_sem_xml"], 1)
        self.assertEqual(
            rel.contadores["simples_anexo0_totalizador_nao_importado"], 1)
        self.assertEqual(rel.erros.get("simples_sem_anexo_ou_competencia", 0), 0)
        self.assertEqual(rel.contadores["simples_excluidos_modelo_ou_escritorio"], 2)

        rel = executar(["fiscal"], self.dir)["fiscal"]
        self.assertEqual(rel.contadores["receitas_mensais_criadas"], 0)
        self.assertEqual(rel.contadores["apuracoes_simples_criadas"], 0)
        self.assertEqual(ReceitaMensal.objects.count(), 1)
