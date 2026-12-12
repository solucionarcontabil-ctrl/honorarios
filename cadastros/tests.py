import json

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from cobranca.models import Cliente
from contabil.models import Conta
from folha.models import Empregado
from xmls.models import Documento

from . import phoenix
from .models import Fornecedor, Produto

CHAVE = "35240111222333000181550010000000011000000010"


def dados_ficticios():
    return {
        "empresas": [
            {"id": "emp-1", "razaoSocial": "Cliente Um", "cnpj": "11222333000181"},
            {"id": "emp-2", "razaoSocial": "Não é cliente", "cnpj": "11444777000161"},
            {"id": "emp-3", "razaoSocial": "Sem CNPJ", "cnpj": ""},
        ],
        "fornecedores": [
            {"id": "for-1", "empresaId": "emp-1", "cnpjCpf": "11.444.777/0001-61", "nome": "Fornecedor A", "uf": "sp"},
            {"id": "for-2", "empresaId": "emp-2", "cnpjCpf": "11222333000181", "nome": "Ignorado"},
        ],
        "produtos": [
            {"empresaId": "emp-1", "codigo": "P1", "descricao": "Parafuso", "ncm": "7318.15.00", "aliquotaIcms": 18},
            {"empresaId": "emp-1", "codigo": "P1", "descricao": "Repetido"},
            {"empresaId": "emp-2", "codigo": "X", "descricao": "Ignorado"},
        ],
        "funcionarios": [
            {"empresaId": "emp-1", "nome": "Fulano Teste", "cpf": "529.982.247-25", "pis": "12345678900",
             "dataNascimento": "1990-05-01", "dataAdmissao": "2020-02-03", "dataDemissao": None, "salarioBase": 2500,
             "jornadaMensal": None, "tipoContrato": "CLT — prazo indeterminado", "dependentes": 2, "cbo": "999999",
             "cargo": "Auxiliar", "banco": "001", "agencia": "1234", "conta": "5678-9", "ativo": True},
            {"empresaId": "emp-1", "nome": "Sem CPF", "cpf": "", "dataAdmissao": "2020-01-01"},
        ],
        "planosPorEmpresa": {
            "emp-1": [
                {"codigo": "1.0.0.00", "classificador": "1.0.0.00", "nome": "ATIVO", "tipo": "S", "natureza": "D"},
                {"codigo": "1.1.0.00", "classificador": "1.1.0.00", "nome": "CIRCULANTE", "tipo": "S", "natureza": "D"},
                {"codigo": "1.1.1.01", "classificador": "1.1.1.01", "nome": "Caixa", "tipo": "A", "natureza": "D"},
                {"codigo": "2.4.0.00", "classificador": "2.4.0.00", "nome": "PATRIMÔNIO LÍQUIDO", "tipo": "S", "natureza": "C"},
                {"codigo": "2.4.1.01", "classificador": "2.4.1.01", "nome": "Capital", "tipo": "A", "natureza": "C"},
                {"codigo": "3.1.0.00", "classificador": "3.1.0.00", "nome": "OPERACIONAIS", "tipo": "S", "natureza": "D"},
                {"codigo": "3.1.1.01", "classificador": "3.1.1.01", "nome": "Aluguel", "tipo": "A", "natureza": "D"},
                {"codigo": "4.1.0.00", "classificador": "4.1.0.00", "nome": "OPERACIONAIS", "tipo": "S", "natureza": "C"},
                {"codigo": "4.1.1.01", "classificador": "4.1.1.01", "nome": "Vendas", "tipo": "A", "natureza": "C"},
            ],
            "emp-2": [{"codigo": "1", "nome": "ATIVO", "tipo": "S", "natureza": "D"}],
        },
        "notasSaida": [
            {"empresaId": "emp-1", "especie": "NF-e", "serie": "1", "numero": "1", "dataEmissao": "2024-01-08",
             "destinatario": "Consumidor", "cfop": "5102", "chaveAcesso": CHAVE, "status": "escriturada",
             "itens": [{"quantidade": 2, "valorUnitario": 10.5, "aliquotaIcms": 18}]},
            {"empresaId": "emp-1", "especie": "NF-e", "numero": "2", "chaveAcesso": "123", "itens": []},
        ],
        "notasEntrada": [
            {"empresaId": "emp-1", "especie": "NF-e", "serie": "1", "numero": "9", "dataEmissao": "2024-02-10",
             "contraparteId": "for-1", "contraparteNome": "Fornecedor A", "cfop": "1102",
             "chaveAcesso": CHAVE.replace("3524011122233300018155", "3524021144477700016155"),
             "itens": [{"quantidade": 1, "valorUnitario": 100, "aliquotaIcms": 12}]},
        ],
    }


def html_muse(dados):
    corpo = json.dumps(dados, ensure_ascii=False).replace("]}", "],}")  # vírgulas sobrando, como no Muse
    return f"<html><script>window.DADOS_REAIS = {corpo};\nfunction x(){{}}</script></html>".encode()


class LeituraTest(TestCase):
    def test_le_html_do_muse_com_virgulas_sobrando(self):
        self.assertEqual(phoenix.ler(html_muse(dados_ficticios()))["empresas"][0]["id"], "emp-1")

    def test_arquivo_sem_dados(self):
        with self.assertRaises(phoenix.ArquivoInvalido):
            phoenix.ler(b"<html>nada aqui</html>")


class ImportacaoTest(TestCase):
    def setUp(self):
        self.c = Cliente.objects.create(nome="Cliente Um", documento="11.222.333/0001-81")

    def test_simulacao_nao_grava(self):
        r = phoenix.importar(dados_ficticios(), simular=True)
        self.assertEqual(r["totais"]["fornecedores"], 1)
        self.assertFalse(Fornecedor.objects.exists())
        self.assertFalse(Documento.objects.exists())

    def test_importa_so_o_que_casa_com_clientes(self):
        r = phoenix.importar(dados_ficticios())
        self.assertEqual(Fornecedor.objects.get().documento, "11444777000161")
        self.assertEqual(Produto.objects.get().descricao, "Parafuso")
        self.assertEqual(r["ignorados"], {"fornecedores": 1, "produtos": 1, "planos": 1})
        e = Empregado.objects.get()
        self.assertEqual((e.cliente, e.cpf, e.matricula, e.cbo, e.horas_mensais), (self.c, "52998224725", 1, "", 220))
        self.assertIn("2 dependente", e.observacoes)
        self.assertEqual(r["totais"]["funcionarios_sem_dados"], 1)

    def test_plano_de_contas(self):
        phoenix.importar(dados_ficticios())
        contas = {c.codigo: c for c in Conta.objects.filter(cliente=self.c)}
        self.assertEqual(len(contas), 9)
        self.assertEqual(contas["2.4.1.01"].natureza, "03")
        self.assertTrue(contas["1.0.0.00"].sintetica)
        self.assertEqual(contas["4.1.1.01"].grupo_dre, "RECEITA_BRUTA")
        self.assertFalse(contas["4.1.1.01"].devedora)
        self.assertTrue(contas["3.1.1.01"].devedora)

    def test_plano_existente_e_mantido(self):
        Conta.objects.create(cliente=self.c, codigo="1", reduzido=1, nome="ATIVO", natureza="01", sintetica=True)
        r = phoenix.importar(dados_ficticios())
        self.assertEqual(Conta.objects.filter(cliente=self.c).count(), 1)
        self.assertEqual(r["totais"]["plano_mantido"], 1)

    def test_notas(self):
        phoenix.importar(dados_ficticios())
        saida = Documento.objects.get(chave=CHAVE)
        self.assertEqual((saida.cliente_emitente, saida.modelo, str(saida.valor_total), str(saida.valor_icms)),
                         (self.c, "NFE", "21.00", "3.78"))
        self.assertTrue(saida.de_phoenix)
        self.assertEqual(json.loads(saida.xml)["origem"], "Phoenix")
        entrada = Documento.objects.exclude(chave=CHAVE).get()
        self.assertEqual((entrada.cliente_destinatario, entrada.emit_doc), (self.c, "11444777000161"))
        self.assertEqual(Documento.objects.count(), 2)  # a nota sem chave válida fica de fora

    def test_repetir_nao_duplica(self):
        phoenix.importar(dados_ficticios())
        r = phoenix.importar(dados_ficticios())
        self.assertNotIn("fornecedores", r["totais"])
        self.assertEqual(r["totais"]["notas_existentes"], 2)
        self.assertEqual(Empregado.objects.count(), 1)

    def test_xml_oficial_substitui_resumo(self):
        from pathlib import Path

        from xmls import services
        xml = (Path(services.__file__).parent / "exemplos" / "nfe_saida.xml").read_bytes()
        chave = "35261111222333000181550010000012341000012345"
        dados = dados_ficticios()
        dados["notasSaida"][0]["chaveAcesso"] = chave
        phoenix.importar(dados)
        self.assertEqual(Documento.objects.get(chave=chave).nome_download, f"{chave}.json")
        lote = services.importar([("nota.xml", xml)])
        self.assertEqual(lote.novos, 1)
        d = Documento.objects.get(chave=chave)
        self.assertFalse(d.de_phoenix)
        self.assertTrue(d.xml.startswith(b"<"))


class TelaTest(TestCase):
    def setUp(self):
        self.c = Cliente.objects.create(nome="Cliente Um", documento="11222333000181")
        U = get_user_model()
        self.admin = U.objects.create_user("adm", password="x", is_staff=True)
        self.equipe = U.objects.create_user("eq", password="x")

    def test_equipe_sem_permissao(self):
        self.client.force_login(self.equipe)
        r = self.client.get("/cadastros/importar-phoenix/")
        self.assertRedirects(r, "/", fetch_redirect_response=False)

    def test_previa_e_confirmacao(self):
        self.client.force_login(self.admin)
        arq = SimpleUploadedFile("muse.html", html_muse(dados_ficticios()), content_type="text/html")
        r = self.client.post("/cadastros/importar-phoenix/", {"arquivo": arq})
        self.assertContains(r, "Prévia")
        self.assertContains(r, "Cliente Um")
        self.assertFalse(Fornecedor.objects.exists())
        token = r.context["token"]
        r = self.client.post("/cadastros/importar-phoenix/", {"confirmar": token})
        self.assertContains(r, "Importação concluída")
        self.assertEqual(Fornecedor.objects.count(), 1)
        r = self.client.post("/cadastros/importar-phoenix/", {"confirmar": token}, follow=True)
        self.assertContains(r, "expirou")

    def test_arquivo_invalido(self):
        self.client.force_login(self.admin)
        arq = SimpleUploadedFile("x.html", b"<html></html>", content_type="text/html")
        r = self.client.post("/cadastros/importar-phoenix/", {"arquivo": arq})
        self.assertContains(r, "Não encontrei os dados do Phoenix")


class CrudTest(TestCase):
    def setUp(self):
        self.c = Cliente.objects.create(nome="Cliente Um", documento="11222333000181")
        self.client.force_login(get_user_model().objects.create_user("eq", password="x"))

    def test_cadastrar_fornecedor_e_produto(self):
        r = self.client.post(f"/cadastros/{self.c.pk}/fornecedores/novo/",
                             {"documento": "11.444.777/0001-61", "nome": "Fornecedor B", "ativo": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Fornecedor.objects.get().documento, "11444777000161")
        self.assertContains(self.client.get(f"/cadastros/{self.c.pk}/fornecedores/?q=Fornecedor"), "Fornecedor B")
        r = self.client.post(f"/cadastros/{self.c.pk}/produtos/novo/",
                             {"codigo": "A1", "descricao": "Caneta", "aliquota_icms": "0", "aliquota_ipi": "0", "ativo": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertContains(self.client.get(f"/cadastros/{self.c.pk}/produtos/"), "Caneta")
