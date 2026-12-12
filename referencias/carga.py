import gzip
import json
from pathlib import Path

PASTA = Path(__file__).resolve().parent / "dados"


def ler(nome):
    with gzip.open(PASTA / f"{nome}.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


def carregar(apps=None):
    """Recarrega todas as tabelas (apaga e insere de novo). Retorna {tabela: quantidade}."""
    from django.apps import apps as reg
    m = (apps or reg).get_model
    Cfop, Cbo, Municipio = m("referencias", "Cfop"), m("referencias", "Cbo"), m("referencias", "Municipio")
    Cid10, Ajuste, Verba = m("referencias", "Cid10"), m("referencias", "AjusteIcmsSped"), m("referencias", "VerbaFolha")
    out = {}

    def trocar(modelo, objs):
        modelo.objects.all().delete()
        modelo.objects.bulk_create(objs, batch_size=2000)
        out[modelo._meta.model_name] = len(objs)

    def unicos(linhas, chave):
        vistos, res = set(), []
        for l in linhas:
            k = chave(l)
            if k not in vistos:
                vistos.add(k)
                res.append(l)
        return res

    trocar(Cfop, [Cfop(codigo=c.strip(), descricao=d) for c, d in unicos(ler("cfop"), lambda l: l[0].strip())])
    trocar(Cbo, [Cbo(codigo=c.strip(), descricao=d[:200]) for c, d in unicos(ler("cbo"), lambda l: l[0].strip())])
    trocar(Municipio, [Municipio(codigo_ibge=c, nome=n, uf=u) for c, n, u in unicos(ler("municipios"), lambda l: l[0])])
    trocar(Cid10, [Cid10(codigo=c.strip(), descricao=d[:250]) for c, d in unicos(ler("cid10"), lambda l: l[0].strip())])
    trocar(Ajuste, [Ajuste(codigo=c.strip(), detalhe=dt, descricao=d) for c, dt, d in ler("icmssped")])
    trocar(Verba, [Verba(codigo=i, descricao=d[:120], tipo=t or 0, inss_codigo=a, irrf_codigo=b, fgts_codigo=f,
                         rubrica_esocial=(r or "")[:6]) for i, d, t, a, b, f, r in unicos(ler("eventos"), lambda l: l[0])])
    return out
