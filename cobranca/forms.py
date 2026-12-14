from datetime import date

from cobranca.equipe import equipe
from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import Cliente, Cobranca, Configuracao, ContaRecebimento, Contrato


class BootstrapMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in self.fields.values():
            if isinstance(campo, forms.DecimalField):
                # aceita "1.234,56" (padrão brasileiro)
                campo.localize = True
                campo.widget = forms.TextInput(attrs={"inputmode": "decimal"})
                campo.widget.is_localized = True
            w = campo.widget
            if isinstance(w, forms.CheckboxInput):
                w.attrs.setdefault("class", "form-check-input")
            elif isinstance(w, forms.Select):
                w.attrs.setdefault("class", "form-select")
            else:
                w.attrs.setdefault("class", "form-control")


DATA = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class ClienteForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Cliente
        fields = [
            "codigo", "nome", "nome_fantasia", "documento", "regime", "responsavel", "conta_recebimento",
            "tem_funcionarios", "inscricao_estadual", "inscricao_municipal",
            "contato", "email", "whatsapp",
            "cep", "endereco", "numero", "bairro", "cidade", "uf",
            "observacoes", "ativo",
        ]
        widgets = {"observacoes": forms.Textarea(attrs={"rows": 3}),
                   "cidade": forms.TextInput(attrs={"data-busca": "municipios", "data-uf": "id_uf"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["responsavel"].queryset = equipe()
        self.fields["responsavel"].label_from_instance = lambda u: u.get_full_name() or u.username
        self.fields["conta_recebimento"].queryset = ContaRecebimento.objects.filter(ativa=True)
        self.fields["conta_recebimento"].empty_label = "Conta do responsável"

    def save(self, commit=True):
        if {"conta_recebimento", "responsavel"} & set(self.changed_data):
            self.instance.asaas_id = ""  # outra conta do Asaas: o cadastro do cliente lá é outro
        return super().save(commit)


class ContratoForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Contrato
        exclude = ["cliente", "criado_em"]
        widgets = {"data_inicio": DATA, "data_fim": DATA, "ultimo_reajuste": DATA}


class CobrancaAvulsaForm(BootstrapMixin, forms.ModelForm):
    competencia_mes = forms.CharField(
        label="competência", widget=forms.DateInput(attrs={"type": "month"}),
        initial=lambda: timezone.localdate().strftime("%Y-%m"),
    )

    class Meta:
        model = Cobranca
        fields = ["cliente", "descricao", "valor", "vencimento", "observacoes"]
        widgets = {"vencimento": DATA, "observacoes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cliente"].queryset = Cliente.objects.filter(ativo=True)

    def clean_competencia_mes(self):
        try:
            ano, mes = self.cleaned_data["competencia_mes"].split("-")
            return date(int(ano), int(mes), 1)
        except (ValueError, AttributeError):
            raise forms.ValidationError("Competência inválida.")


class BaixaForm(BootstrapMixin, forms.Form):
    data_pagamento = forms.DateField(label="data do pagamento", widget=DATA, initial=timezone.localdate)
    valor_pago = forms.DecimalField(label="valor pago (R$)", max_digits=12, decimal_places=2)
    forma = forms.ChoiceField(label="forma", choices=Cobranca.FORMAS_RECEBIMENTO)
    observacao = forms.CharField(label="observação", required=False)


class ContaRecebimentoForm(BootstrapMixin, forms.ModelForm):
    documento = forms.CharField(label="CPF/CNPJ do titular", max_length=18, required=False)

    class Meta:
        model = ContaRecebimento
        fields = ["nome", "responsavel", "nome_titular", "titular", "documento", "chave_pix", "cidade",
                  "dados_bancarios", "asaas_variavel", "padrao", "ativa"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["responsavel"].queryset = equipe()
        self.fields["responsavel"].label_from_instance = lambda u: u.get_full_name() or u.username

    def clean_documento(self):
        from .validators import cnpj_valido, cpf_valido, so_digitos
        d = so_digitos(self.cleaned_data["documento"])
        if d and not ((len(d) == 11 and cpf_valido(d)) or (len(d) == 14 and cnpj_valido(d))):
            raise forms.ValidationError("CPF ou CNPJ inválido.")
        return d

    def clean_asaas_variavel(self):
        return self.cleaned_data["asaas_variavel"].strip().upper()


class ConfiguracaoForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Configuracao
        exclude = ["chave_pix", "nome_recebedor_pix"]  # agora ficam em Contas de recebimento
        widgets = {
            "mensagem_cobranca": forms.Textarea(attrs={"rows": 6}),
            "mensagem_atraso": forms.Textarea(attrs={"rows": 6}),
        }
