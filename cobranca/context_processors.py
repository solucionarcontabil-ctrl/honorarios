from django.db.models import F
from django.utils import timezone

from .models import Cliente, Configuracao

MESES = [(1, "jan"), (2, "fev"), (3, "mar"), (4, "abr"), (5, "mai"), (6, "jun"), (7, "jul"), (8, "ago"), (9, "set"),
         (10, "out"), (11, "nov"), (12, "dez")]
MESES_LONGOS = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
                "novembro", "dezembro"]


def _iniciais(texto):
    partes = [p for p in (texto or "").split() if p[:1].isalnum() and p.lower() not in ("de", "da", "do", "dos", "das", "e")]
    return ("".join(p[0] for p in partes[:2]) or "SC").upper()


def escritorio(request):
    config = Configuracao.atual()
    config.iniciais = _iniciais(config.nome_escritorio)
    if not request.user.is_authenticated:
        return {"escritorio_publico": config}
    if getattr(request, "acesso_portal", None):
        return {"escritorio": config}
    from rentabilidade.models import Apontamento

    from .ativa import menu
    comp = getattr(request, "competencia", timezone.localdate().replace(day=1))
    ano = timezone.localdate().year
    return {
        "escritorio": config,
        "cronometro": Apontamento.objects.filter(usuario=request.user, em_andamento=True).select_related("cliente").first(),
        "menu": menu(request) if hasattr(request, "empresa_ativa") else [],
        "empresa_ativa": getattr(request, "empresa_ativa", None),
        "competencia": comp,
        "competencia_nome": f"{MESES_LONGOS[comp.month]}/{comp.year}",
        "seletor_meses": MESES,
        "seletor_anos": sorted({*range(ano - 5, ano + 2), comp.year}),
        # pelo código, como no Domínio: digitar o número na lista já leva à empresa
        "clientes_ativos": Cliente.objects.filter(ativo=True).only("pk", "codigo", "nome", "nome_fantasia")
        .order_by(F("codigo").asc(nulls_last=True), "nome"),
        "iniciais_usuario": _iniciais(request.user.get_full_name() or request.user.username),
    }
