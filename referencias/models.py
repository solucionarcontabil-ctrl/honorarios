"""Tabelas oficiais de referência (vindas do Muse / bases .BTR do Contmatic).

São só para consulta e para preencher descrições: o sistema não calcula nada a partir delas.
"""
from django.db import models


class Cfop(models.Model):
    codigo = models.CharField(max_length=4, primary_key=True)
    descricao = models.TextField()

    class Meta:
        ordering = ["codigo"]
        verbose_name = "CFOP"


class Cbo(models.Model):
    codigo = models.CharField(max_length=6, primary_key=True)
    descricao = models.CharField(max_length=200)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "CBO"


class Municipio(models.Model):
    codigo_ibge = models.PositiveIntegerField(primary_key=True)
    nome = models.CharField(max_length=80, db_index=True)
    uf = models.CharField(max_length=2)

    class Meta:
        ordering = ["uf", "nome"]
        verbose_name = "município"


class Cid10(models.Model):
    codigo = models.CharField(max_length=5, primary_key=True)
    descricao = models.CharField(max_length=250)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "CID-10"


class AjusteIcmsSped(models.Model):
    """Tabela 5.x de códigos de ajuste do ICMS no SPED Fiscal (o código se repete por contexto)."""

    codigo = models.CharField(max_length=12, db_index=True)
    detalhe = models.CharField("tabela", max_length=10)
    descricao = models.TextField()

    class Meta:
        ordering = ["codigo", "detalhe"]
        verbose_name = "código de ajuste ICMS (SPED)"


class VerbaFolha(models.Model):
    """Catálogo de verbas (eventos) do Contmatic. Incidências em código próprio, ainda a validar."""

    TIPOS = {1: "Provento", 2: "Desconto", 3: "Base / informativo", 4: "Base / informativo"}
    codigo = models.PositiveIntegerField(primary_key=True)
    descricao = models.CharField(max_length=120)
    tipo = models.PositiveSmallIntegerField()
    inss_codigo = models.PositiveSmallIntegerField(null=True)
    irrf_codigo = models.PositiveSmallIntegerField(null=True)
    fgts_codigo = models.PositiveSmallIntegerField(null=True)
    rubrica_esocial = models.CharField("natureza da rubrica (eSocial)", max_length=6, blank=True)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "verba de folha"
        verbose_name_plural = "verbas de folha"

    @property
    def tipo_nome(self):
        return self.TIPOS.get(self.tipo, str(self.tipo))
