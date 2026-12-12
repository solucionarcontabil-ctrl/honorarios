from django.contrib.auth import get_user_model
from django.test import TestCase

from cobranca.models import Cliente

from .models import Cbo, Cfop, Cid10, Municipio, VerbaFolha


class CargaTest(TestCase):
    def test_tabelas_oficiais_carregadas(self):
        self.assertGreater(Cfop.objects.count(), 500)
        self.assertGreater(Cbo.objects.count(), 2500)
        self.assertGreater(Municipio.objects.count(), 5500)
        self.assertGreater(Cid10.objects.count(), 10000)
        self.assertGreater(VerbaFolha.objects.count(), 500)
        self.assertTrue(Cfop.objects.filter(codigo="5102").exists())
        self.assertEqual(Municipio.objects.get(codigo_ibge="3550308").uf, "SP")


class TelasTest(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("eq", password="x"))

    def test_tabelas_e_busca(self):
        self.assertContains(self.client.get("/referencias/?t=cfop&q=5102"), "5102")
        self.assertContains(self.client.get("/referencias/?t=municipios&q=campinas"), "Campinas")
        r = self.client.get("/referencias/busca/municipios/?q=Campinas").json()
        self.assertIn({"valor": "Campinas", "texto": "Campinas / SP", "uf": "SP"}, r["itens"])
        self.assertTrue(self.client.get("/referencias/busca/cbo/?q=contador").json()["itens"])
        self.assertEqual(self.client.get("/referencias/busca/senhas/?q=ab").json(), {"itens": []})

    def test_cbo_validado_no_cadastro_do_empregado(self):
        from folha.views import EmpregadoForm
        c = Cliente.objects.create(nome="Cliente", documento="11222333000181")
        f = EmpregadoForm({"cbo": "999999"})
        f.is_valid()
        self.assertIn("cbo", f.errors)
        f = EmpregadoForm({"cbo": Cbo.objects.first().codigo})
        f.is_valid()
        self.assertNotIn("cbo", f.errors)
        self.assertTrue(c.pk)
