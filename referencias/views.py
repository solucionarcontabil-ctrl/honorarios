from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render

from .models import AjusteIcmsSped, Cbo, Cfop, Cid10, Municipio, VerbaFolha

TABELAS = {
    "cfop": ("CFOP", Cfop, ["codigo", "descricao"], ["Código", "Descrição"]),
    "cbo": ("CBO — ocupações", Cbo, ["codigo", "descricao"], ["Código", "Ocupação"]),
    "municipios": ("Municípios (IBGE)", Municipio, ["codigo_ibge", "nome", "uf"], ["Código IBGE", "Município", "UF"]),
    "cid10": ("CID-10", Cid10, ["codigo", "descricao"], ["Código", "Descrição"]),
    "icms": ("Ajustes ICMS (SPED)", AjusteIcmsSped, ["codigo", "detalhe", "descricao"], ["Código", "Tabela", "Descrição"]),
    "verbas": ("Verbas de folha", VerbaFolha, ["codigo", "descricao", "tipo_nome", "rubrica_esocial", "incidencias"],
               ["Código", "Verba", "Tipo", "Natureza eSocial", "INSS / IRRF / FGTS (código Contmatic)"]),
}


def _filtro(modelo, campos, q):
    f = Q()
    for c in campos:
        if c in ("tipo_nome", "incidencias"):
            continue
        campo = modelo._meta.get_field(c)
        if campo.get_internal_type() in ("PositiveIntegerField", "IntegerField"):
            if q.isdigit():
                f |= Q(**{c: int(q)})
        else:
            f |= Q(**{f"{c}__icontains": q})
    return f


@login_required
def tabelas(request):
    chave = request.GET.get("t", "cfop")
    if chave not in TABELAS:
        chave = "cfop"
    titulo, modelo, campos, cab = TABELAS[chave]
    q = request.GET.get("q", "").strip()
    qs = modelo.objects.all()
    if q:
        qs = qs.filter(_filtro(modelo, campos, q))
    if chave == "municipios" and request.GET.get("uf"):
        qs = qs.filter(uf=request.GET["uf"].upper())
    pagina = Paginator(qs, 100).get_page(request.GET.get("p"))
    linhas = []
    for o in pagina:
        if chave == "verbas":
            linhas.append([o.codigo, o.descricao, o.tipo_nome, o.rubrica_esocial,
                           f"{o.inss_codigo} / {o.irrf_codigo} / {o.fgts_codigo}"])
        else:
            linhas.append([getattr(o, c) for c in campos])
    abas = [(k, v[0], v[1].objects.count()) for k, v in TABELAS.items()]
    return render(request, "referencias/tabelas.html", {"chave": chave, "titulo": titulo, "cab": cab, "linhas": linhas,
                                                        "pagina": pagina, "q": q, "abas": abas})


@login_required
def busca(request, chave):
    """Autocompletar (CBO, CFOP, municípios): até 20 resultados em JSON."""
    q = request.GET.get("q", "").strip()
    if chave not in ("cbo", "cfop", "municipios") or len(q) < 2:
        return JsonResponse({"itens": []})
    titulo, modelo, campos, _ = TABELAS[chave]
    itens = modelo.objects.filter(_filtro(modelo, campos, q))[:20]
    if chave == "municipios":
        dados = [{"valor": m.nome, "texto": f"{m.nome} / {m.uf}", "uf": m.uf} for m in itens]
    else:
        dados = [{"valor": i.codigo, "texto": f"{i.codigo} — {i.descricao[:90]}"} for i in itens]
    return JsonResponse({"itens": dados})
