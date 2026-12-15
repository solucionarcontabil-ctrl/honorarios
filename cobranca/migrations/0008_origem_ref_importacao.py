# origem_ref em Contrato/Cobranca: chave de idempotência da importação do
# Domínio (importar_dominio). Vazio = registro criado na tela.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cobranca", "0007_codigo_cliente"),
    ]

    operations = [
        migrations.AddField(
            model_name="contrato",
            name="origem_ref",
            field=models.CharField(
                blank=True,
                db_index=True,
                editable=False,
                help_text="Chave do registro na origem quando importado (ex.: DOMINIO:HRCONTRATO:12). "
                "É a chave de idempotência da importação; vazio = criado na tela.",
                max_length=60,
            ),
        ),
        migrations.AddField(
            model_name="cobranca",
            name="origem_ref",
            field=models.CharField(
                blank=True,
                db_index=True,
                editable=False,
                help_text="Chave do registro na origem quando importado (ex.: DOMINIO:HRITEM:1:1:1:1). "
                "É a chave de idempotência da importação; vazio = criada na tela.",
                max_length=60,
            ),
        ),
        migrations.AddConstraint(
            model_name="contrato",
            constraint=models.UniqueConstraint(
                condition=models.Q(("origem_ref", ""), _negated=True),
                fields=("origem_ref",),
                name="contrato_origem_ref_unica",
            ),
        ),
        migrations.AddConstraint(
            model_name="cobranca",
            constraint=models.UniqueConstraint(
                condition=models.Q(("origem_ref", ""), _negated=True),
                fields=("origem_ref",),
                name="cobranca_origem_ref_unica",
            ),
        ),
    ]
