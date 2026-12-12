"""Importação dos dados do Phoenix (arquivo HTML gerado no Muse, bloco window.DADOS_REAIS).

Regras combinadas com o escritório:
- Os clientes continuam sendo os cadastrados aqui (vindos do Domínio). Do Phoenix só entram dados de
  empresas cujo CNPJ bate com um cliente já cadastrado; o resto é ignorado.
- Entram: fornecedores, produtos, funcionários, plano de contas (só se o cliente ainda não tiver) e notas.
- Nada é sobrescrito: o que já existe (mesmo CNPJ/CPF, código ou chave de acesso) fica como está.
- O arquivo é lido como texto/JSON; nenhum código JavaScript dele é executado.
"""
import gzip
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction

from cobranca.models import Cliente
from cobranca.validators import so_digitos

from .models import Fornecedor, Produto

MARCADOR = "window.DADOS_REAIS"
TAMANHO_MAXIMO = 60 * 1024 * 1024


class ArquivoInvalido(Exception):
    pass


def ler(conteudo):
    """Recebe os bytes do HTML do Muse (ou de um .json) e devolve o dicionário de dados."""
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ArquivoInvalido("Arquivo grande demais.")
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ArquivoInvalido("O arquivo não está em UTF-8. Envie o HTML exportado pelo Muse.")
    pos = texto.find(MARCADOR)
    if pos >= 0:
        pos = texto.find("{", pos)
    elif texto.lstrip().startswith("{"):
        pos = texto.find("{")
    if pos < 0:
        raise ArquivoInvalido("Não encontrei os dados do Phoenix (window.DADOS_REAIS) neste arquivo.")
    trecho = re.sub(r",(\s*[\]}])", r"\1", texto[pos:])  # o Muse deixa vírgula sobrando no fim das listas
    try:
        dados, _ = json.JSONDecoder().raw_decode(trecho)
    except ValueError as e:
        raise ArquivoInvalido(f"Os dados do Phoenix estão com formato inesperado ({e.msg}).")
    if not isinstance(dados, dict) or not isinstance(dados.get("empresas"), list):
        raise ArquivoInvalido("Os dados não têm a lista de empresas do Phoenix.")
    return dados


# ---------------------------------------------------------------- utilidades

def _lista(dados, chave):
    v = dados.get(chave)
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _txt(v, n):
    if v is None:
        return ""
    return str(v).strip()[:n]


def _data(v):
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _dec(v, casas="0.01"):
    try:
        return Decimal(str(v or 0)).quantize(Decimal(casas), ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return Decimal("0")


def mapear_empresas(dados):
    """{empresaId do Phoenix: Cliente} só para CNPJs que já são clientes."""
    clientes = {c.documento: c for c in Cliente.objects.all()}
    mapa = {}
    for e in _lista(dados, "empresas"):
        doc = so_digitos(e.get("cnpj") or "")
        if doc and doc in clientes and e.get("id"):
            mapa[e["id"]] = clientes[doc]
    return mapa


# ---------------------------------------------------------------- importação

def importar(dados, simular=False):
    """Importa e devolve o resumo por cliente. Com simular=True, desfaz tudo no fim (prévia exata)."""
    resumo = {"clientes": defaultdict(Counter), "ignorados": Counter(), "avisos": []}
    try:
        with transaction.atomic():
            _importar(dados, resumo)
            if simular:
                raise _Simulacao
    except _Simulacao:
        pass
    linhas = sorted(((c, dict(v)) for c, v in resumo["clientes"].items()), key=lambda x: x[0].nome)
    totais = Counter()
    for _, v in linhas:
        totais.update(v)
    return {"linhas": linhas, "totais": dict(totais), "ignorados": dict(resumo["ignorados"]), "avisos": resumo["avisos"],
            "empresas_phoenix": len(_lista(dados, "empresas")), "simulado": simular}


class _Simulacao(Exception):
    pass


def _importar(dados, resumo):
    mapa = mapear_empresas(dados)
    for c in set(mapa.values()):
        resumo["clientes"][c]["casou"] = 1
    _fornecedores(dados, mapa, resumo)
    _produtos(dados, mapa, resumo)
    _funcionarios(dados, mapa, resumo)
    _planos(dados, mapa, resumo)
    _notas(dados, mapa, resumo)


def _fornecedores(dados, mapa, resumo):
    for f in _lista(dados, "fornecedores"):
        c = mapa.get(f.get("empresaId"))
        if not c:
            resumo["ignorados"]["fornecedores"] += 1
            continue
        doc = so_digitos(f.get("cnpjCpf") or "")[:14]
        if doc and Fornecedor.objects.filter(cliente=c, documento=doc).exists():
            resumo["clientes"][c]["fornecedores_existentes"] += 1
            continue
        Fornecedor.objects.create(
            cliente=c, documento=doc, nome=_txt(f.get("nome"), 150) or "(sem nome)", ie=_txt(f.get("ie"), 20),
            im=_txt(f.get("im"), 20), endereco=_txt(f.get("endereco"), 150), bairro=_txt(f.get("bairro"), 80),
            cep=so_digitos(f.get("cep") or "")[:8], cidade=_txt(f.get("municipio"), 80), uf=_txt(f.get("uf"), 2).upper(),
            telefone=_txt(f.get("telefone"), 20), email=_txt(f.get("email"), 254),
            conta_contabil=_txt(f.get("contaContabil"), 30), ativo=f.get("ativo") is not False, origem="PHOENIX",
        )
        resumo["clientes"][c]["fornecedores"] += 1


def _produtos(dados, mapa, resumo):
    for p in _lista(dados, "produtos"):
        c = mapa.get(p.get("empresaId"))
        if not c:
            resumo["ignorados"]["produtos"] += 1
            continue
        codigo = _txt(p.get("codigo") or p.get("id"), 40)
        if Produto.objects.filter(cliente=c, codigo=codigo).exists():
            resumo["clientes"][c]["produtos_existentes"] += 1
            continue
        Produto.objects.create(
            cliente=c, codigo=codigo, descricao=_txt(p.get("descricao"), 200) or "(sem descrição)",
            grupo=_txt(p.get("grupo"), 60), unidade=_txt(p.get("unidade"), 6), ncm=so_digitos(p.get("ncm") or "")[:8],
            cfop=so_digitos(p.get("cfop") or "")[:4], situacao_tributaria=_txt(p.get("situacaoTributaria"), 4),
            aliquota_icms=_dec(p.get("aliquotaIcms")), aliquota_ipi=_dec(p.get("aliquotaIpi")),
            ativo=p.get("ativo") is not False, origem="PHOENIX",
        )
        resumo["clientes"][c]["produtos"] += 1


def _contrato(tipo):
    t = (tipo or "").lower()
    if "experi" in t:
        return "EXPERIENCIA"
    if "determinado" in t and "indeterminado" not in t:
        return "DETERMINADO"
    return "INDETERMINADO"


def _funcionarios(dados, mapa, resumo):
    from folha.models import Empregado
    from folha.services import proxima_matricula
    from referencias.models import Cbo

    for f in _lista(dados, "funcionarios"):
        c = mapa.get(f.get("empresaId"))
        if not c:
            resumo["ignorados"]["funcionarios"] += 1
            continue
        cpf = so_digitos(f.get("cpf") or "")
        admissao = _data(f.get("dataAdmissao"))
        if not cpf or not admissao:
            resumo["clientes"][c]["funcionarios_sem_dados"] += 1
            continue
        if Empregado.objects.filter(cliente=c, cpf=cpf).exists():
            resumo["clientes"][c]["funcionarios_existentes"] += 1
            continue
        cbo = so_digitos(f.get("cbo") or "")
        if cbo and not Cbo.objects.filter(codigo=cbo).exists():
            cbo = ""
        banco = " / ".join(x for x in (_txt(f.get("banco"), 40), _txt(f.get("agencia"), 20), _txt(f.get("conta"), 30)) if x)
        obs = ["Importado do Phoenix."]
        try:
            n_dep = int(f.get("dependentes") or 0)
        except (TypeError, ValueError):
            n_dep = 0
        if n_dep:
            obs.append(f"O Phoenix informa {n_dep} dependente(s): cadastrar nome e nascimento na ficha.")
        if f.get("rg"):
            obs.append(f"RG: {_txt(f.get('rg'), 20)}")
        demissao = _data(f.get("dataDemissao"))
        Empregado.objects.create(
            cliente=c, matricula=proxima_matricula(c), nome=_txt(f.get("nome"), 150) or "(sem nome)", cpf=cpf,
            nis=so_digitos(f.get("pis") or "")[:14], nascimento=_data(f.get("dataNascimento")),
            cargo=_txt(f.get("cargo"), 100), cbo=cbo, admissao=admissao, contrato=_contrato(f.get("tipoContrato")),
            salario=_dec(f.get("salarioBase")), horas_mensais=int(f.get("jornadaMensal") or 220),
            banco=banco[:120], demissao=demissao, ativo=bool(f.get("ativo", True)) and not demissao,
            observacoes="\n".join(obs),
        )
        resumo["clientes"][c]["funcionarios"] += 1
        if n_dep:
            resumo["clientes"][c]["dependentes_a_cadastrar"] += n_dep


def _natureza(codigo, nomes_nivel2):
    """Natureza da ECD a partir do 1º dígito e do nome do grupo de 2º nível."""
    grupo = nomes_nivel2.get(codigo[:3], "").upper()
    if "COMPENS" in grupo:
        return "05"
    d = codigo[:1]
    if d == "1":
        return "01"
    if d == "2":
        if "PATRIM" in grupo or "RESULTADO" in grupo or "ENCERRAMENTO" in grupo or "ZERAMENTO" in grupo:
            return "03"
        return "02"
    if d in "3456":
        return "04"
    return "09"


def _grupo_dre(codigo, natureza_dc, nomes_nivel2):
    grupo = nomes_nivel2.get(codigo[:3], "").upper()
    nao_oper = "NAO" in grupo.replace("Ã", "A") or "OUTRAS" in grupo
    if natureza_dc == "C":
        return "OUTRAS_RECEITAS" if nao_oper else "RECEITA_BRUTA"
    if codigo[:1] == "5" or "CUSTO" in grupo:
        return "CUSTOS"
    return "OUTRAS_DESPESAS" if nao_oper else "DESP_OPERACIONAIS"


def _planos(dados, mapa, resumo):
    from contabil.models import Conta

    planos = dados.get("planosPorEmpresa")
    if not isinstance(planos, dict):
        return
    for emp_id, contas in planos.items():
        c = mapa.get(emp_id)
        if not c:
            resumo["ignorados"]["planos"] += 1
            continue
        if not isinstance(contas, list):
            continue
        if Conta.objects.filter(cliente=c).exists():
            resumo["clientes"][c]["plano_mantido"] = 1
            continue
        linhas = [x for x in contas if isinstance(x, dict) and (x.get("classificador") or x.get("codigo"))]
        nomes_nivel2 = {}
        for x in linhas:
            cod = str(x.get("classificador") or x.get("codigo"))
            if re.fullmatch(r"\d\.\d[.0]*", cod):
                nomes_nivel2.setdefault(cod[:3], str(x.get("nome") or ""))
        vistos = set()
        for i, x in enumerate(sorted(linhas, key=lambda x: str(x.get("classificador") or x.get("codigo"))), start=1):
            cod = _txt(x.get("classificador") or x.get("codigo"), 30)
            if cod in vistos:
                continue
            vistos.add(cod)
            sintetica = x.get("tipo") == "S"
            nat = _natureza(cod, nomes_nivel2)
            Conta.objects.create(
                cliente=c, codigo=cod, reduzido=i, nome=_txt(x.get("nome"), 150) or cod, natureza=nat,
                sintetica=sintetica,
                grupo_dre=_grupo_dre(cod, x.get("natureza"), nomes_nivel2) if nat == "04" and not sintetica else "",
            )
        resumo["clientes"][c]["contas"] += len(vistos)


MODELOS = {"NF-E": "NFE", "NFC-E": "NFCE", "CT-E": "CTE", "NFS-E": "NFSE"}


def _notas(dados, mapa, resumo):
    from xmls.models import Documento

    fornecedores = {f.get("id"): f for f in _lista(dados, "fornecedores")}
    for tipo, chave_lista in (("saida", "notasSaida"), ("entrada", "notasEntrada")):
        for n in _lista(dados, chave_lista):
            c = mapa.get(n.get("empresaId"))
            if not c:
                resumo["ignorados"]["notas"] += 1
                continue
            chave = so_digitos(n.get("chaveAcesso") or "")
            modelo = MODELOS.get(_txt(n.get("especie"), 10).upper())
            if len(chave) != 44 or not modelo:
                resumo["clientes"][c]["notas_sem_chave"] += 1
                continue
            if Documento.objects.filter(chave=chave).exists():
                resumo["clientes"][c]["notas_existentes"] += 1
                continue
            emissao = _data(n.get("dataEmissao"))
            itens = [i for i in n.get("itens") or [] if isinstance(i, dict)]
            total = sum((_dec(Decimal(str(i.get("quantidade") or 0)) * Decimal(str(i.get("valorUnitario") or 0)))
                         for i in itens), Decimal("0"))
            icms = sum((_dec(Decimal(str(i.get("quantidade") or 0)) * Decimal(str(i.get("valorUnitario") or 0))
                             * _dec(i.get("aliquotaIcms")) / 100) for i in itens), Decimal("0"))
            cfop = so_digitos(n.get("cfop") or "")[:4]
            if tipo == "saida":
                emit_doc, emit_nome, emit_uf = c.documento, c.nome, getattr(c, "uf", "") or ""
                dest_doc, dest_nome = "", _txt(n.get("destinatario"), 150)
                cli_emit, cli_dest = c, None
                operacao = "ENTRADA" if cfop[:1] in ("1", "2", "3") else "SAIDA"
            else:
                forn = fornecedores.get(n.get("contraparteId")) or {}
                emit_doc = so_digitos(forn.get("cnpjCpf") or "")[:14]
                emit_nome = _txt(n.get("contraparteNome") or forn.get("nome"), 150)
                emit_uf = _txt(forn.get("uf"), 2).upper()
                dest_doc, dest_nome = c.documento, c.nome
                cli_emit, cli_dest = None, c
                operacao = "SAIDA"
            resumo_json = {"origem": "Phoenix", "tipo": tipo, **{k: v for k, v in n.items() if k != "empresaId"}}
            Documento.objects.create(
                chave=chave, modelo=modelo, numero=_txt(n.get("numero"), 20), serie=_txt(n.get("serie"), 5),
                emissao=emissao, competencia=emissao.replace(day=1) if emissao else None,
                emit_doc=emit_doc, emit_nome=emit_nome, emit_uf=emit_uf[:2], dest_doc=dest_doc, dest_nome=dest_nome,
                cliente_emitente=cli_emit, cliente_destinatario=cli_dest, tipo_operacao=operacao,
                natureza="Importada do Phoenix", situacao="AUTORIZADA", valor_total=total, valor_icms=icms,
                cfops={cfop: str(total)} if cfop else {}, nome_arquivo=f"phoenix-{chave}.json",
                xml_gz=gzip.compress(json.dumps(resumo_json, ensure_ascii=False, default=str).encode("utf-8")),
            )
            resumo["clientes"][c][f"notas_{tipo}"] += 1
