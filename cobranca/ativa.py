"""Empresa ativa e competência (como no layout do Muse / Domínio).

A equipe trabalha numa empresa por vez: ela fica numa barra fixa no topo e os módulos
do menu abrem direto nela. Na barra escolhe-se só o ano de trabalho; as telas que pedem um mês
usam o mês atual (ano corrente), dezembro (anos passados) ou janeiro (anos futuros).
Ambas ficam na sessão do usuário (cada pessoa tem a sua).
"""
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Cliente

CHAVE_EMPRESA = "empresa_ativa"
CHAVE_ANO = "ano"
CHAVE_COMP = "competencia"  # versão antiga (mês e ano); lida só para não perder a escolha
# rotas cujo parâmetro identifica um cliente: abrir a tela já ativa a empresa
PARAMETROS_CLIENTE = ("cid", "cliente_id")
ROTAS_PK_CLIENTE = {"cliente_detalhe", "cliente_editar"}
PARAMETROS_MES = ("competencia", "mes")


def ano_de(request):
    hoje = timezone.localdate()
    try:
        ano = int(request.session.get(CHAVE_ANO) or str(request.session.get(CHAVE_COMP))[:4])
    except (TypeError, ValueError):
        return hoje.year
    return ano if 1990 <= ano <= hoje.year + 5 else hoje.year


def competencia_do_ano(ano):
    """Mês padrão das telas dentro do ano escolhido."""
    hoje = timezone.localdate()
    if ano == hoje.year:
        return hoje.replace(day=1)
    return date(ano, 12 if ano < hoje.year else 1, 1)


def competencia_de(request):
    return competencia_do_ano(ano_de(request))


class EmpresaAtivaMiddleware:
    """Define request.empresa_ativa e request.competencia para a equipe."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.empresa_ativa = None
        request.ano = ano_de(request)
        request.competencia = competencia_do_ano(request.ano)
        if request.user.is_authenticated and not getattr(request, "acesso_portal", None):
            cid = request.session.get(CHAVE_EMPRESA)
            if cid:
                request.empresa_ativa = Cliente.objects.filter(pk=cid, ativo=True).first()
                if not request.empresa_ativa:
                    request.session.pop(CHAVE_EMPRESA, None)
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not request.user.is_authenticated or getattr(request, "acesso_portal", None):
            return None
        cid = next((view_kwargs[p] for p in PARAMETROS_CLIENTE if p in view_kwargs), None)
        if cid is None and request.resolver_match and request.resolver_match.url_name in ROTAS_PK_CLIENTE:
            cid = view_kwargs.get("pk")
        if cid and (not request.empresa_ativa or request.empresa_ativa.pk != int(cid)):
            c = Cliente.objects.filter(pk=cid, ativo=True).first()
            if c:
                request.session[CHAVE_EMPRESA] = c.pk
                request.empresa_ativa = c
        return None


def _seguro(url, padrao="/"):
    return url if url and url.startswith("/") and not url.startswith("//") else padrao


def _trocar_mes_na_url(url, comp):
    """Se a tela de origem já filtra por mês (?competencia= / ?mes=), troca pelo novo."""
    partes = urlsplit(url)
    q = parse_qsl(partes.query, keep_blank_values=True)
    if not any(k in PARAMETROS_MES for k, _ in q):
        return url
    q = [(k, f"{comp:%Y-%m}" if k in PARAMETROS_MES else v) for k, v in q]
    return urlunsplit(partes._replace(query=urlencode(q)))


@login_required
@require_POST
def ativar(request):
    destino = _seguro(request.POST.get("proximo"), reverse("painel"))
    cid = request.POST.get("cliente")
    if cid:
        c = get_object_or_404(Cliente, pk=cid, ativo=True)
        request.session[CHAVE_EMPRESA] = c.pk
        # se a tela atual é de outro cliente, vai para a mesma tela da nova empresa
        for antigo in (f"/{request.empresa_ativa.pk}/" if request.empresa_ativa else None,):
            if antigo and antigo in destino:
                destino = destino.replace(antigo, f"/{c.pk}/", 1)
    else:
        request.session.pop(CHAVE_EMPRESA, None)
    return redirect(destino)


@login_required
@require_POST
def competencia(request):
    """Troca o ano de trabalho (setas ‹ › ou a lista)."""
    ano = ano_de(request)
    acao = request.POST.get("acao")
    if acao in ("anterior", "proximo"):
        ano += -1 if acao == "anterior" else 1
    else:
        try:
            ano = int(request.POST.get("ano"))
        except (TypeError, ValueError):
            pass
    ano = max(1990, min(ano, timezone.localdate().year + 5))
    request.session[CHAVE_ANO] = ano
    request.session.pop(CHAVE_COMP, None)
    nova = competencia_do_ano(ano)
    return redirect(_trocar_mes_na_url(_seguro(request.POST.get("proximo"), reverse("painel")), nova))


# ------------------------------------------------------------------ menu lateral
def _item(rotulo, icone, url, *prefixos, exato=False):
    return {"rotulo": rotulo, "icone": icone, "url": url, "prefixos": prefixos or (url,), "exato": exato}


def menu(request):
    e = request.empresa_ativa
    comp = f"{request.competencia:%Y-%m}"
    if e:
        modulos = [
            _item("Visão da empresa", "bi-building", reverse("cliente_detalhe", args=[e.pk]), f"/clientes/{e.pk}/"),
            _item("Contábil", "bi-journal-text", reverse("contabil_cliente", args=[e.pk]), f"/contabil/{e.pk}/"),
            _item("Plano de contas", "bi-diagram-3", reverse("contabil_plano", args=[e.pk]), f"/contabil/{e.pk}/plano/"),
            _item("Fiscal", "bi-percent", reverse("fiscal_cliente", args=[e.pk]), f"/fiscal/{e.pk}/"),
            _item("Notas fiscais (XML)", "bi-filetype-xml", reverse("xml_cliente", args=[e.pk]) + f"?competencia={comp}",
                  f"/xml/cliente/{e.pk}/"),
            _item("Folha de pagamento", "bi-person-vcard", reverse("folha_cliente", args=[e.pk]), f"/folha/{e.pk}/"),
            _item("Fornecedores", "bi-truck", reverse("fornecedores", args=[e.pk]), f"/cadastros/{e.pk}/fornecedores/"),
            _item("Produtos", "bi-box-seam", reverse("produtos", args=[e.pk]), f"/cadastros/{e.pk}/produtos/"),
        ]
    else:
        modulos = [
            _item("Contábil", "bi-journal-text", reverse("contabil"), "/contabil/"),
            _item("Fiscal", "bi-percent", reverse("fiscal"), "/fiscal/"),
            _item("Notas fiscais (XML)", "bi-filetype-xml", reverse("xml_central") + f"?competencia={comp}", "/xml/"),
            _item("Folha de pagamento", "bi-person-vcard", reverse("folha"), "/folha/"),
        ]
    secoes = [
        ("", [_item("Painel", "bi-grid-1x2", reverse("painel"), exato=True),
              _item("Empresas / Clientes", "bi-buildings", reverse("clientes"), "/clientes/", exato=False)]),
        ("Empresa ativa" if e else "Módulos", modulos),
        ("Escritório", [
            _item("Obrigações e tarefas", "bi-calendar-check", reverse("obrig_entregas") + f"?mes={comp}", "/obrigacoes/", "/tarefas/"),
            _item("Honorários", "bi-cash-coin", reverse("cobrancas"), "/cobrancas/", "/gerar/", "/inadimplencia/", "/reajustes/"),
            _item("Portal do cliente", "bi-globe2", reverse("documentos"), "/documentos/", "/protocolos/", "/acessos/", "/avisos/"),
            _item("Certificados", "bi-shield-lock", reverse("certificados"), "/certificados/"),
            _item("Horas e rentabilidade", "bi-stopwatch", reverse("horas"), "/horas/", "/rentabilidade/", "/equipe/"),
        ]),
        ("Sistema", [
            _item("Tabelas de referência", "bi-book", reverse("referencias"), "/referencias/", "/folha/tabelas/"),
            _item("Integrações Receita", "bi-bank", reverse("integracoes"), "/integracoes/"),
            _item("Configurações", "bi-gear", reverse("configuracao"), "/configuracoes/"),
        ]),
    ]
    if request.user.is_staff:
        secoes[-1][1].insert(2, _item("Contas de recebimento", "bi-wallet2", reverse("contas_recebimento"),
                                      "/configuracoes/contas/"))
        secoes[-1][1].insert(3, _item("Importar do Phoenix", "bi-box-arrow-in-down", reverse("importar_phoenix"),
                                      "/cadastros/importar-phoenix/"))
    caminho = request.path
    # quando há empresa ativa, as rotas da empresa não devem acender o item genérico
    for _, itens in secoes:
        for i in itens:
            i["ativo"] = caminho == i["prefixos"][0] if i["exato"] else any(caminho.startswith(p) for p in i["prefixos"])
    # "Empresas / Clientes" não acende dentro da visão da empresa ativa
    if e and caminho.startswith(f"/clientes/{e.pk}/"):
        secoes[0][1][1]["ativo"] = False
    # "Contábil" não acende quando o item mais específico (Plano de contas) está ativo
    for _, itens in secoes:
        especificos = [i for i in itens if i["ativo"]]
        if len(especificos) > 1:
            maior = max(especificos, key=lambda i: max(len(p) for p in i["prefixos"]))
            for i in especificos:
                i["ativo"] = i is maior
    return secoes
