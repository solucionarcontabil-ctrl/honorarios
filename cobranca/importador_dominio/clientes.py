"""Etapa clientes: geempre -> cobranca.Cliente (+ PerfilFiscal.início).

Decisões (ver IMPORTADOR-ETAPAS-B.md):
- Empresas-modelo (código >= 9000) e o escritório (código 199) ficam fora,
  contados no relatório. Inativas (stat_emp='I') entram com ativo=False.
- Regime sempre OUTRO: o código de regime do Domínio não é confiável
  (rfed_emp/REGIME_FEDERAL quase sempre o mesmo valor, divergindo da
  consulta de optantes) — completar depois, nunca supor Simples.
- Responsável: geempre.codi_con -> GeContador.nome_con -> usuário cujo nome
  completo casa (mesma regra do importador da ficha). Sem GeContador.jsonl
  ou sem casamento, responsável fica vazio e entra no contador.
- Documento vazio ou fora de 11/14 dígitos: cliente NÃO é criado (o model
  exige documento único; inventar um seria pior) e entra no contador de
  erros. Documento com DV inválido entra como está na origem (fiel ao
  Domínio) e é contado à parte para correção manual.
- Cliente que já existe (por código ou documento): só completa campo vazio;
  ativo/regime/nome existentes não são sobrescritos.
"""
from cobranca.importacao import _usuario_por_nome
from cobranca.models import Cliente
from cobranca.validators import cnpj_valido, cpf_valido

from .base import (CODIGO_ESCRITORIO, CODIGO_MODELO_MIN, carregar, data_iso,
                   digitos, email_valido, inteiro, texto)


def _responsaveis(diretorio, rel):
    """{codi_con: usuário} a partir de GeContador.jsonl (opcional)."""
    contadores = carregar(diretorio, "GeContador", rel)
    if not contadores:
        return {}
    mapa = {}
    for linha in contadores:
        codigo = inteiro(linha.get("codi_con"))
        usuario = _usuario_por_nome(texto(linha.get("nome_con")))
        if codigo is not None and usuario is not None:
            mapa[codigo] = usuario
    rel.conta("contadores_casados_com_usuario", len(mapa))
    return mapa


def _campos(linha, responsavel):
    nome = texto(linha.get("razao_emp"), 150) or texto(linha.get("nome_emp"), 150)
    fantasia = texto(linha.get("fantasia_emp"), 150) or texto(linha.get("apel_emp"), 150)
    if fantasia == nome:
        fantasia = ""
    ddd, fone = digitos(linha.get("dddf_emp")), digitos(linha.get("fone_emp"))
    observacoes = f"Importado do Domínio (código {inteiro(linha.get('codi_emp'))})."
    cnae = texto(linha.get("cnae_emp"))
    if cnae:
        observacoes += f" CNAE {cnae}."
    return {
        "nome": nome,
        "nome_fantasia": fantasia,
        "regime": "OUTRO",
        "responsavel": responsavel,
        "inscricao_estadual": texto(linha.get("iest_emp"), 20),
        "inscricao_municipal": texto(linha.get("imun_emp"), 20),
        "contato": texto(linha.get("rleg_emp"), 100),
        "email": email_valido(linha.get("email_emp")),
        "whatsapp": (ddd + fone)[:20] if fone else "",
        "cep": digitos(linha.get("cepe_emp"))[:9],
        "endereco": texto(linha.get("ende_emp"), 150),
        "numero": texto(linha.get("nume_emp"), 20),
        "bairro": texto(linha.get("bair_emp"), 80),
        "cidade": texto(linha.get("cida_emp"), 80),
        "uf": texto(linha.get("esta_emp"), 2).upper(),
        "observacoes": observacoes,
        "ativo": texto(linha.get("stat_emp")).upper() != "I",
    }


def _completar_vazios(cliente, campos, rel):
    mudou = False
    for campo, valor in campos.items():
        if campo in ("ativo", "regime", "observacoes"):
            continue  # existente não é sobrescrito nesses campos
        atual = getattr(cliente, campo)
        if valor and not atual:
            setattr(cliente, campo, valor)
            mudou = True
    if mudou:
        cliente.save()
        rel.conta("clientes_atualizados")
    return mudou


def _perfil_fiscal(cliente, linha, rel):
    inicio = data_iso(linha.get("dtinicio_emp"))
    if not inicio:
        return
    from fiscal.models import PerfilFiscal

    perfil, criado = PerfilFiscal.objects.get_or_create(cliente=cliente)
    if criado or not perfil.data_inicio_atividade:
        perfil.data_inicio_atividade = inicio
        perfil.save(update_fields=["data_inicio_atividade"])
        rel.conta("perfis_fiscais_inicio_atividade")


def importar(diretorio, rel):
    linhas = carregar(diretorio, "geempre", rel)
    if linhas is None:
        rel.erro("geempre_ausente_etapa_clientes_nao_executada")
        return
    responsaveis = _responsaveis(diretorio, rel)
    rel.conta("linhas_geempre", len(linhas))

    por_codigo = {c.codigo: c for c in Cliente.objects.exclude(codigo__isnull=True)}
    por_documento = {c.documento: c for c in Cliente.objects.all()}
    documentos_vistos = set()

    for linha in linhas:
        codigo = inteiro(linha.get("codi_emp"))
        if codigo is None:
            rel.erro("sem_codigo")
            continue
        if codigo >= CODIGO_MODELO_MIN:
            rel.conta("excluidas_empresas_modelo")
            continue
        if codigo == CODIGO_ESCRITORIO:
            rel.conta("excluido_escritorio")
            continue
        documento = digitos(linha.get("cgce_emp"))
        if len(documento) not in (11, 14):
            rel.erro("documento_vazio_ou_invalido_nao_importado")
            continue
        if documento in documentos_vistos:
            rel.erro("documento_duplicado_na_origem")
            continue
        documentos_vistos.add(documento)
        if not (cnpj_valido(documento) if len(documento) == 14 else cpf_valido(documento)):
            rel.conta("documento_dv_invalido_importado_como_na_origem")

        responsavel = responsaveis.get(inteiro(linha.get("codi_con")))
        if responsavel is None:
            rel.conta("sem_responsavel_casado")
        campos = _campos(linha, responsavel)
        if not campos["nome"]:
            rel.erro("sem_nome_nao_importado")
            continue
        if not campos["ativo"]:
            rel.conta("inativas")

        existente = por_codigo.get(codigo) or por_documento.get(documento)
        if existente is not None:
            if existente.codigo is None and codigo not in por_codigo:
                existente.codigo = codigo
                existente.save(update_fields=["codigo"])
                por_codigo[codigo] = existente
            _completar_vazios(existente, campos, rel)
            rel.conta("clientes_existentes")
            _perfil_fiscal(existente, linha, rel)
            continue

        cliente = Cliente.objects.create(codigo=codigo, documento=documento, **campos)
        por_codigo[codigo] = cliente
        por_documento[documento] = cliente
        rel.conta("clientes_criados")
        _perfil_fiscal(cliente, linha, rel)

    # Conferência cruzada com o módulo de honorários, quando o arquivo existe.
    hr = carregar(diretorio, "HRCLIENTE", rel)
    if hr is not None:
        codigos_hr = {inteiro(l.get("I_CLIENTE")) for l in hr}
        reais = {inteiro(l.get("codi_emp")) for l in linhas
                 if inteiro(l.get("codi_emp")) is not None
                 and inteiro(l.get("codi_emp")) < CODIGO_MODELO_MIN
                 and inteiro(l.get("codi_emp")) != CODIGO_ESCRITORIO}
        rel.conta("clientes_reais_sem_cadastro_honorarios", len(reais - codigos_hr))
