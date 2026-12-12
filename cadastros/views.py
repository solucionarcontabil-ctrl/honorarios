from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from cobranca.forms import BootstrapMixin
from cobranca.models import Cliente
from cobranca.validators import so_digitos

from .models import Fornecedor, Produto


class FornecedorForm(BootstrapMixin, forms.ModelForm):
    documento = forms.CharField(label="CNPJ/CPF", max_length=18, required=False)  # aceita com pontuação

    class Meta:
        model = Fornecedor
        exclude = ["cliente"]

    def clean_documento(self):
        from cobranca.validators import cnpj_valido, cpf_valido
        doc = so_digitos(self.cleaned_data["documento"])
        if doc and not ((len(doc) == 14 and cnpj_valido(doc)) or (len(doc) == 11 and cpf_valido(doc))):
            raise forms.ValidationError("CNPJ ou CPF inválido.")
        return doc


class ProdutoForm(BootstrapMixin, forms.ModelForm):
    class Meta:
        model = Produto
        exclude = ["cliente"]


CONFIG = {
    "fornecedores": (Fornecedor, FornecedorForm, "Fornecedores", ["nome", "documento", "cidade"]),
    "produtos": (Produto, ProdutoForm, "Produtos", ["descricao", "codigo", "ncm"]),
}


def _lista(request, cid, tipo):
    c = get_object_or_404(Cliente, pk=cid)
    modelo, _, titulo, busca = CONFIG[tipo]
    qs = modelo.objects.filter(cliente=c)
    q = request.GET.get("q", "").strip()
    if q:
        f = Q()
        for campo in busca:
            f |= Q(**{f"{campo}__icontains": so_digitos(q) if campo == "documento" and so_digitos(q) else q})
        qs = qs.filter(f)
    if request.GET.get("inativos") != "1":
        qs = qs.filter(ativo=True)
    pagina = Paginator(qs, 100).get_page(request.GET.get("p"))
    return render(request, f"cadastros/{tipo}.html", {"c": c, "pagina": pagina, "q": q, "titulo": titulo, "tipo": tipo,
                                                      "total": modelo.objects.filter(cliente=c).count()})


def _form(request, cid, tipo, pk=None):
    c = get_object_or_404(Cliente, pk=cid)
    modelo, Form, titulo, _ = CONFIG[tipo]
    obj = get_object_or_404(modelo, pk=pk, cliente=c) if pk else None
    form = Form(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        o = form.save(commit=False)
        o.cliente = c
        try:
            o.validate_constraints()
            o.save()
            messages.success(request, "Cadastro salvo.")
            return redirect(tipo, cid=c.pk)
        except forms.ValidationError:
            form.add_error(None, "Já existe um cadastro com esse documento/código nesta empresa.")
    return render(request, "cobranca/form.html", {"form": form, "titulo": f"{titulo[:-1]} — {c}", "voltar": f"/cadastros/{c.pk}/{tipo}/"})


@login_required
def fornecedores(request, cid):
    return _lista(request, cid, "fornecedores")


@login_required
def produtos(request, cid):
    return _lista(request, cid, "produtos")


@login_required
def fornecedor_form(request, cid, pk=None):
    return _form(request, cid, "fornecedores", pk)


@login_required
def produto_form(request, cid, pk=None):
    return _form(request, cid, "produtos", pk)


# ---------------------------------------------------------------- importação do Phoenix

def _arquivo_temporario(token):
    import tempfile
    from pathlib import Path
    if not token or not token.isalnum():
        return None
    return Path(tempfile.gettempdir()) / f"phoenix-{token}.json.gz"


@login_required
def importar_phoenix(request):
    import gzip
    import json
    import secrets

    from . import phoenix

    if not request.user.is_staff:
        messages.error(request, "Só o administrador pode importar dados do Phoenix.")
        return redirect("painel")
    ctx = {}
    if request.method == "POST" and request.POST.get("confirmar"):
        caminho = _arquivo_temporario(request.session.get("phoenix_token", ""))
        if not caminho or caminho.name != f"phoenix-{request.POST['confirmar']}.json.gz" or not caminho.exists():
            messages.error(request, "A prévia expirou. Envie o arquivo de novo.")
            return redirect("importar_phoenix")
        dados = json.loads(gzip.decompress(caminho.read_bytes()))
        caminho.unlink(missing_ok=True)
        request.session.pop("phoenix_token", None)
        ctx["resultado"] = phoenix.importar(dados)
        messages.success(request, "Dados do Phoenix importados.")
    elif request.method == "POST":
        arquivo = request.FILES.get("arquivo")
        if not arquivo:
            messages.error(request, "Escolha o arquivo HTML do Muse.")
        else:
            try:
                dados = phoenix.ler(arquivo.read())
            except phoenix.ArquivoInvalido as e:
                messages.error(request, str(e))
            else:
                ctx["resultado"] = phoenix.importar(dados, simular=True)
                if ctx["resultado"]["linhas"]:
                    token = secrets.token_hex(16)
                    antigo = _arquivo_temporario(request.session.get("phoenix_token", ""))
                    if antigo:
                        antigo.unlink(missing_ok=True)
                    _arquivo_temporario(token).write_bytes(gzip.compress(json.dumps(dados).encode("utf-8")))
                    request.session["phoenix_token"] = token
                    ctx["token"] = token
    return render(request, "cadastros/importar_phoenix.html", ctx)
