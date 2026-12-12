from django.db import models

from cobranca.models import Cliente


class Fornecedor(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="fornecedores")
    documento = models.CharField("CNPJ/CPF", max_length=14, blank=True, db_index=True)
    nome = models.CharField("razão social / nome", max_length=150)
    ie = models.CharField("inscrição estadual", max_length=20, blank=True)
    im = models.CharField("inscrição municipal", max_length=20, blank=True)
    endereco = models.CharField("endereço", max_length=150, blank=True)
    bairro = models.CharField(max_length=80, blank=True)
    cep = models.CharField(max_length=9, blank=True)
    cidade = models.CharField(max_length=80, blank=True)
    uf = models.CharField("UF", max_length=2, blank=True)
    telefone = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    conta_contabil = models.CharField("conta contábil", max_length=30, blank=True,
                                      help_text="Código ou reduzido no plano de contas da empresa.")
    ativo = models.BooleanField(default=True)
    origem = models.CharField(max_length=10, default="MANUAL", editable=False)

    class Meta:
        ordering = ["nome"]
        verbose_name_plural = "fornecedores"
        constraints = [models.UniqueConstraint(fields=["cliente", "documento"], condition=~models.Q(documento=""),
                                               name="fornecedor_unico_por_empresa")]

    def __str__(self):
        return self.nome

    @property
    def documento_formatado(self):
        d = self.documento
        if len(d) == 14:
            return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
        if len(d) == 11:
            return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
        return d


class Produto(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="produtos")
    codigo = models.CharField("código", max_length=60)
    descricao = models.CharField("descrição", max_length=200)
    grupo = models.CharField(max_length=60, blank=True)
    unidade = models.CharField(max_length=6, blank=True)
    ncm = models.CharField("NCM", max_length=10, blank=True)
    cfop = models.CharField("CFOP padrão", max_length=4, blank=True)
    situacao_tributaria = models.CharField("CST/CSOSN", max_length=4, blank=True)
    aliquota_icms = models.DecimalField("alíquota ICMS (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    aliquota_ipi = models.DecimalField("alíquota IPI (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    ativo = models.BooleanField(default=True)
    origem = models.CharField(max_length=10, default="MANUAL", editable=False)

    class Meta:
        ordering = ["descricao"]
        unique_together = [("cliente", "codigo")]

    def __str__(self):
        return f"{self.codigo} — {self.descricao}"
