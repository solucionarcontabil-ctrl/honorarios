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
    class Meta:
        model = Fornecedor
        exclude = ["cliente"]

    def clean_documento(self):
        return so_digitos(self.cleaned_data["documento"])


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
