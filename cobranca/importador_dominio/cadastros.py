"""Etapa cadastros: effornece -> Fornecedor, efprodutos -> Produto.

Regra canônica: fornecedor/produto sempre pendurados no Cliente dono
(codi_emp), nunca num cadastro geral. Linhas de empresa-modelo (>= 9000),
do escritório (199) ou de empresa que não virou Cliente são contadas e
puladas. Idempotente: fornecedor por (cliente, documento) — sem documento,
por (cliente, nome normalizado); produto por (cliente, codigo).

efclientes (clientes dos clientes) não tem model destino no sistema:
é só contado (linhas e empresas donas) e fica arquivado no JSONL de
origem até existir um cadastro próprio para ele — nunca entra em Clientes.
"""
from .base import (clientes_por_codigo, decimal_, digitos, email_valido,
                   empresa_importavel, inteiro, ler_jsonl, normalizar_nome,
                   texto)

LOTE = 500


def _dono(linha, clientes, rel, rotulo):
    codigo = inteiro(linha.get("codi_emp"))
    if not empresa_importavel(codigo):
        rel.conta(f"{rotulo}_excluidos_modelo_ou_escritorio")
        return None
    cliente = clientes.get(codigo)
    if cliente is None:
        rel.conta(f"{rotulo}_sem_cliente_importado")
    return cliente


def _fornecedores(diretorio, rel, clientes):
    from cadastros.models import Fornecedor

    linhas = ler_jsonl(diretorio, "effornece")
    if linhas is None:
        rel.conta("arquivo_ausente_effornece")
        return
    chaves = set()
    for cliente_id, documento, nome in Fornecedor.objects.values_list(
            "cliente_id", "documento", "nome"):
        chaves.add((cliente_id, documento) if documento
                   else (cliente_id, "NOME:" + normalizar_nome(nome)))
    novas = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_effornece")
            continue
        rel.conta("linhas_effornece")
        cliente = _dono(linha, clientes, rel, "fornecedores")
        if cliente is None:
            continue
        nome = texto(linha.get("nome_for"), 150) or texto(linha.get("nomr_for"), 150)
        if not nome:
            rel.erro("fornecedor_sem_nome")
            continue
        documento = digitos(linha.get("cgce_for"))[:14]
        chave = (cliente.pk, documento) if documento \
            else (cliente.pk, "NOME:" + normalizar_nome(nome))
        if chave in chaves:
            rel.conta("fornecedores_existentes")
            continue
        chaves.add(chave)
        endereco = texto(linha.get("ende_for"))
        numero = texto(linha.get("nume_for"))
        if numero:
            endereco = f"{endereco}, {numero}" if endereco else numero
        ddd, fone = digitos(linha.get("dddf_for")), digitos(linha.get("fone_for"))
        novas.append(Fornecedor(
            cliente=cliente, documento=documento, nome=nome,
            ie=texto(linha.get("insc_for"), 20), im=texto(linha.get("imun_for"), 20),
            endereco=endereco[:150], bairro=texto(linha.get("bair_for"), 80),
            cep=digitos(linha.get("cepe_for"))[:9], cidade=texto(linha.get("cida_for"), 80),
            uf=texto(linha.get("sigl_est"), 2).upper(),
            telefone=(ddd + fone)[:20] if fone else "",
            email=email_valido(linha.get("email_for")),
            conta_contabil=texto(linha.get("codi_cta"), 30),
            origem="DOMINIO"))
        rel.conta("fornecedores_criados")
        if len(novas) >= LOTE:
            Fornecedor.objects.bulk_create(novas, batch_size=LOTE)
            novas = []
    if novas:
        Fornecedor.objects.bulk_create(novas, batch_size=LOTE)


def _aliquota(valor):
    aliquota = decimal_(valor)
    if aliquota is None or not 0 <= aliquota <= 100:
        return None
    return aliquota


def _produtos(diretorio, rel, clientes):
    from cadastros.models import Produto

    linhas = ler_jsonl(diretorio, "efprodutos")
    if linhas is None:
        rel.conta("arquivo_ausente_efprodutos")
        return
    chaves = set(Produto.objects.values_list("cliente_id", "codigo"))
    novos = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_efprodutos")
            continue
        rel.conta("linhas_efprodutos")
        cliente = _dono(linha, clientes, rel, "produtos")
        if cliente is None:
            continue
        codigo = texto(linha.get("codi_pdi"), 60)
        descricao = texto(linha.get("desc_pdi"), 200)
        if not codigo or not descricao:
            rel.erro("produto_sem_codigo_ou_descricao")
            continue
        chave = (cliente.pk, codigo)
        if chave in chaves:
            rel.conta("produtos_existentes")
            continue
        chaves.add(chave)
        novos.append(Produto(
            cliente=cliente, codigo=codigo, descricao=descricao,
            grupo=texto(linha.get("codi_gru"), 60),
            unidade=texto(linha.get("unid_pdi"), 6),
            ncm=digitos(linha.get("cncm_pdi"))[:8],
            situacao_tributaria=texto(linha.get("cst_pdi"), 4),
            aliquota_icms=_aliquota(linha.get("aicms_pdi")),
            aliquota_ipi=_aliquota(linha.get("aipi_pdi")),
            origem="DOMINIO"))
        rel.conta("produtos_criados")
        if len(novos) >= LOTE:
            Produto.objects.bulk_create(novos, batch_size=LOTE)
            novos = []
    if novos:
        Produto.objects.bulk_create(novos, batch_size=LOTE)


def _clientes_dos_clientes(diretorio, rel):
    linhas = ler_jsonl(diretorio, "efclientes")
    if linhas is None:
        rel.conta("arquivo_ausente_efclientes")
        return
    donos = set()
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_efclientes")
            continue
        if empresa_importavel(inteiro(linha.get("codi_emp"))):
            rel.conta("clientes_dos_clientes_arquivados_sem_model_destino")
            donos.add(inteiro(linha.get("codi_emp")))
        else:
            rel.conta("clientes_dos_clientes_excluidos_modelo_ou_escritorio")
    rel.conta("clientes_dos_clientes_empresas_donas", len(donos - {None}))


def importar(diretorio, rel):
    clientes = clientes_por_codigo()
    _fornecedores(diretorio, rel, clientes)
    _produtos(diretorio, rel, clientes)
    _clientes_dos_clientes(diretorio, rel)
