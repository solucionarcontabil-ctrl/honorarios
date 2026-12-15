"""ReceitaMensal.origem passa a aceitar DOMINIO (importador Domínio, frente C).

Amplia max_length de 6 para 7 e acrescenta a escolha; nenhum dado é
alterado (origens existentes XML/MANUAL continuam válidas).
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("fiscal", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="receitamensal",
            name="origem",
            field=models.CharField(
                choices=[("XML", "Notas fiscais"), ("MANUAL", "Digitado"),
                         ("DOMINIO", "Importado do Domínio")],
                default="MANUAL", max_length=7),
        ),
    ]
