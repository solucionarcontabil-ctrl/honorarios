from django import template

register = template.Library()
_cache = {}


@register.filter
def cfop_nome(codigo):
    """Descrição do CFOP (para dicas nas telas)."""
    if not _cache:
        from referencias.models import Cfop
        _cache.update(Cfop.objects.values_list("codigo", "descricao"))
    return _cache.get(str(codigo).strip(), "")
