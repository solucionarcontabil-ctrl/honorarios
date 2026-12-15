"""Etapa folha: foempregados/fofilhos/fomovtoserv/FOFERIAS_GOZO -> models folha.

Decisões (ver IMPORTADOR-ETAPAS-C.md):
- Empregado por (cliente, matricula); sem matricula na origem usa
  i_empregados (contado). A origem fica em observacoes
  (DOMINIO:FOEMPREGADOS:<emp>:<i_empregados>) para religar dependentes,
  férias e holerites em reimportação. Existente não é alterado, salvo
  completar demissao/ativo vazios a partir de forescisoes.
- Tipo: pró-labore quando CATEGORIA_ESOCIAL é 7xx ou tipo_contrib='E';
  aprendiz quando categoria eSocial 103; senão empregado CLT.
  categoria_esocial vem direto da origem; cargo fica vazio (só há
  i_cargos, sem focargos extraído).
- foeventos (verbas por empresa) NÃO entra em referencias.VerbaFolha:
  esse catálogo é global (Contmatic) e os códigos colidem entre empresas.
  As verbas são usadas só como dicionário (nome/prov_desc) dos holerites
  e ficam arquivadas no JSONL, contadas.
- fomovtoserv -> Folha+Holerite por tipo_proces confirmado na carga de
  teste pelos eventos/meses: 11 mensal, 41 adiantamento salarial,
  51 13º 1ª parcela (novembro), 52 13º integral (dezembro); 60/61 são
  férias (sem Folha.TIPOS correspondente) e ficam contados/arquivados.
- foeventos só traz empresas-modelo: o dicionário de verbas casa por
  (empresa, evento) e, na falta, por evento quando nome/prov_desc são
  consistentes entre as empresas-modelo (1.831/1.837 na carga).
  Itens do holerite são os valores da origem (sem recalcular); bases de
  INSS/IRRF/FGTS ficam 0 (focalculosbases usa i_cadbases sem de-para).
- Férias vêm de FOFERIAS_GOZO (período aquisitivo vem na própria linha);
  aquisitivos sem gozo, rescisões (motivo sem de-para para Rescisao.TIPOS),
  afastamentos e guias (sem model) são contados e arquivados.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .base import (carregar, clientes_por_codigo, data_iso, decimal_, digitos,
                   email_valido, empresa_importavel, inteiro, ler_jsonl,
                   normalizar_nome, texto)

LOTE = 500
TIPO_PROCES = {11: "MENSAL", 41: "ADIANTAMENTO",
               51: "DECIMO1", 52: "DECIMO2"}


def _sim(valor):
    return texto(valor).upper() in {"S", "1", "Y", "SIM", "TRUE"} or valor is True


def _dono(linha, clientes, rel, rotulo, campo="codi_emp"):
    codigo = inteiro(linha.get(campo)) or inteiro(linha.get("CODI_EMP"))
    if not empresa_importavel(codigo):
        rel.conta(f"{rotulo}_excluidos_modelo_ou_escritorio")
        return None
    cliente = clientes.get(codigo)
    if cliente is None:
        rel.conta(f"{rotulo}_sem_cliente_importado")
    return cliente


def _demissoes(diretorio, rel):
    """{(codi_emp, i_empregados): data demissão mais recente} de forescisoes."""
    linhas = ler_jsonl(diretorio, "forescisoes")
    saida = {}
    if linhas is None:
        rel.conta("arquivo_ausente_forescisoes")
        return saida
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_forescisoes")
            continue
        rel.conta("rescisoes_arquivadas_motivo_sem_de_para")
        chave = (inteiro(linha.get("codi_emp")), inteiro(linha.get("i_empregados")))
        demissao = data_iso(linha.get("demissao"))
        if demissao and (chave not in saida or demissao > saida[chave]):
            saida[chave] = demissao
    return saida


def _empregados(diretorio, rel, clientes, demissoes):
    """Devolve {(codi_emp, i_empregados): Empregado}."""
    from folha.models import Empregado

    linhas = ler_jsonl(diretorio, "foempregados")
    mapa = {}
    if linhas is None:
        rel.conta("arquivo_ausente_foempregados")
        return mapa
    existentes = {(e.cliente_id, e.matricula): e for e in Empregado.objects.all()}
    novos, completar = [], []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_foempregados")
            continue
        rel.conta("linhas_foempregados")
        cliente = _dono(linha, clientes, rel, "empregados")
        if cliente is None:
            continue
        codi_emp = inteiro(linha.get("codi_emp"))
        i_emp = inteiro(linha.get("i_empregados"))
        nome = texto(linha.get("nome"), 150)
        cpf = digitos(linha.get("cpf"))[:14]
        admissao = data_iso(linha.get("admissao"))
        salario = decimal_(linha.get("salario"))
        if not nome or len(cpf) != 11 or admissao is None or salario is None or salario < 0:
            rel.erro("empregado_sem_nome_cpf_admissao_ou_salario")
            continue
        matricula = inteiro(linha.get("matricula"))
        if matricula is None or matricula <= 0:
            matricula = i_emp
            rel.conta("empregados_matricula_fallback_i_empregados")
        if matricula is None or matricula <= 0:
            rel.erro("empregado_sem_matricula_nem_i_empregados")
            continue
        demissao = demissoes.get((codi_emp, i_emp))
        atual = existentes.get((cliente.pk, matricula))
        if atual is not None:
            rel.conta("empregados_existentes")
            mapa[(codi_emp, i_emp)] = atual
            if demissao and atual.demissao is None:
                atual.demissao, atual.ativo = demissao, False
                completar.append(atual)
                rel.conta("empregados_demissao_completada")
            continue
        categoria_esocial = texto(linha.get("CATEGORIA_ESOCIAL"), 4)
        if categoria_esocial.startswith("7") or texto(linha.get("tipo_contrib")).upper() == "E":
            tipo = "PROLABORE"
        elif categoria_esocial == "103":
            tipo = "APRENDIZ"
        else:
            tipo = "EMPREGADO"
        horas = inteiro(linha.get("horas_mes"))
        if horas is None or not 1 <= horas <= 744:
            horas = 220
            rel.conta("empregados_horas_mensais_padrao_220")
        fim = data_iso(linha.get("fim_praz_det"))
        endereco = texto(linha.get("endereco"))
        for parte in (texto(linha.get("numero_end")), texto(linha.get("bairro")),
                      texto(linha.get("cidade")), texto(linha.get("estado"))):
            if parte:
                endereco = f"{endereco} - {parte}" if endereco else parte
        ddd = digitos(linha.get("DDD_CELULAR")) or digitos(linha.get("DDD_FONE"))
        fone = digitos(linha.get("CELULAR")) or digitos(linha.get("fone"))
        empregado = Empregado(
            cliente=cliente, matricula=matricula, nome=nome, cpf=cpf,
            nis=digitos(linha.get("pis"))[:14],
            nascimento=data_iso(linha.get("data_nascimento")),
            email=email_valido(linha.get("EMAIL")),
            telefone=(ddd + fone)[:20] if fone else "",
            endereco=endereco[:250], tipo=tipo,
            categoria_esocial=categoria_esocial,
            admissao=admissao,
            contrato="DETERMINADO" if fim else "INDETERMINADO",
            fim_contrato=fim, salario=salario.quantize(Decimal("0.01")),
            horas_mensais=horas,
            banco=texto(linha.get("conta_corr"), 120),
            demissao=demissao, ativo=demissao is None,
            observacoes=f"Importado do Domínio (DOMINIO:FOEMPREGADOS:{codi_emp}:{i_emp}).")
        existentes[(cliente.pk, matricula)] = empregado
        mapa[(codi_emp, i_emp)] = empregado
        novos.append(empregado)
        rel.conta("empregados_criados")
        if demissao:
            rel.conta("empregados_criados_desligados")
        if len(novos) >= LOTE:
            Empregado.objects.bulk_create(novos, batch_size=LOTE)
            novos = []
    if novos:
        Empregado.objects.bulk_create(novos, batch_size=LOTE)
    if completar:
        Empregado.objects.bulk_update(completar, ["demissao", "ativo"], batch_size=LOTE)
    if any(e.pk is None for e in mapa.values()):
        por_matricula = {(e.cliente_id, e.matricula): e for e in Empregado.objects.filter(
            cliente_id__in={c.pk for c in clientes.values()})}
        mapa = {chave: por_matricula[(e.cliente_id, e.matricula)]
                for chave, e in mapa.items()}
    # tem_funcionarios: corrige o False deixado pela etapa clientes
    from cobranca.models import Cliente
    com_ativos = {e.cliente_id for e in mapa.values() if e.ativo and e.tipo != "PROLABORE"}
    atualizar = [c for c in clientes.values()
                 if c.pk in com_ativos and not c.tem_funcionarios]
    for cliente in atualizar:
        cliente.tem_funcionarios = True
    if atualizar:
        Cliente.objects.bulk_update(atualizar, ["tem_funcionarios"], batch_size=LOTE)
        rel.conta("clientes_tem_funcionarios_corrigido", len(atualizar))
    return mapa


def _dependentes(diretorio, rel, clientes, empregados):
    from folha.models import Dependente

    linhas = ler_jsonl(diretorio, "fofilhos")
    if linhas is None:
        rel.conta("arquivo_ausente_fofilhos")
        return
    existentes = {(d.empregado_id, normalizar_nome(d.nome), d.nascimento)
                  for d in Dependente.objects.all()}
    novos = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_fofilhos")
            continue
        rel.conta("linhas_fofilhos")
        if _dono(linha, clientes, rel, "dependentes") is None:
            continue
        empregado = empregados.get((inteiro(linha.get("codi_emp")),
                                    inteiro(linha.get("i_empregados"))))
        nome = texto(linha.get("nome"), 150)
        nascimento = data_iso(linha.get("data_nascto"))
        if empregado is None:
            rel.erro("dependente_empregado_nao_importado")
            continue
        if not nome or nascimento is None:
            rel.erro("dependente_sem_nome_ou_nascimento")
            continue
        chave = (empregado.pk, normalizar_nome(nome), nascimento)
        if chave in existentes:
            rel.conta("dependentes_existentes")
            continue
        existentes.add(chave)
        filho = _sim(linha.get("filho"))
        novos.append(Dependente(
            empregado=empregado, nome=nome,
            cpf=digitos(linha.get("CPF"))[:14], nascimento=nascimento,
            parentesco="Filho(a)" if filho else "Dependente",
            ir=_sim(linha.get("dependente")),
            salario_familia=filho,
            invalido=_sim(linha.get("POSSUI_DEFICIENCIA_FISICA_MENTAL"))))
        rel.conta("dependentes_criados")
        if len(novos) >= LOTE:
            Dependente.objects.bulk_create(novos, batch_size=LOTE)
            novos = []
    if novos:
        Dependente.objects.bulk_create(novos, batch_size=LOTE)


def _verbas(diretorio, rel):
    """Dicionário {(codi_emp, i_eventos): (nome, prov_desc)}; verbas arquivadas."""
    linhas = ler_jsonl(diretorio, "foeventos")
    verbas = {}
    if linhas is None:
        rel.conta("arquivo_ausente_foeventos")
        return verbas
    por_evento = {}
    ambiguos = set()
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_foeventos")
            continue
        rel.conta("verbas_arquivadas_catalogo_global_nao_comporta_por_empresa")
        evento = inteiro(linha.get("i_eventos"))
        valor = (texto(linha.get("nome"), 120),
                 texto(linha.get("prov_desc")).upper())
        verbas[(inteiro(linha.get("codi_emp")), evento)] = valor
        if evento in por_evento and por_evento[evento] != valor:
            ambiguos.add(evento)
        por_evento.setdefault(evento, valor)
    for evento, valor in por_evento.items():
        if evento not in ambiguos:
            verbas[(None, evento)] = valor
    return verbas


def _holerites(diretorio, rel, clientes, empregados, verbas):
    from folha.models import Folha, Holerite

    linhas = ler_jsonl(diretorio, "fomovtoserv")
    if linhas is None:
        rel.conta("arquivo_ausente_fomovtoserv")
        return
    # agrupa itens por (cliente, competência, tipo, empregado)
    grupos = defaultdict(list)
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_fomovtoserv")
            continue
        rel.conta("linhas_fomovtoserv")
        cliente = _dono(linha, clientes, rel, "movimento_folha")
        if cliente is None:
            continue
        tipo_proces = inteiro(linha.get("tipo_proces"))
        rel.conta(f"movimento_tipo_proces_{tipo_proces}")
        tipo = TIPO_PROCES.get(tipo_proces)
        if tipo is None:
            rel.conta("movimento_arquivado_tipo_proces_sem_folha_correspondente")
            continue
        empregado = empregados.get((inteiro(linha.get("codi_emp")),
                                    inteiro(linha.get("i_empregados"))))
        data = data_iso(linha.get("data"))
        valor = decimal_(linha.get("valor_cal"))
        if empregado is None or data is None or valor is None:
            rel.erro("movimento_sem_empregado_data_ou_valor")
            continue
        competencia = date(data.year, data.month, 1)
        grupos[(cliente.pk, competencia, tipo, empregado.pk)].append(
            (linha, empregado, valor))
    if not grupos:
        return
    folhas = {(f.cliente_id, f.competencia, f.tipo): f for f in Folha.objects.all()}
    holerites_existentes = set(Holerite.objects.values_list("folha_id", "empregado_id"))
    novas_folhas, novos_holerites = [], []
    for (cliente_id, competencia, tipo, _emp_id), itens in grupos.items():
        folha = folhas.get((cliente_id, competencia, tipo))
        if folha is None:
            folha = Folha(cliente_id=cliente_id, competencia=competencia, tipo=tipo,
                          fechada=True,
                          resumo={"origem": "DOMINIO", "importada": True})
            folhas[(cliente_id, competencia, tipo)] = folha
            novas_folhas.append(folha)
            rel.conta("folhas_criadas")
    if novas_folhas:
        Folha.objects.bulk_create(novas_folhas, batch_size=LOTE)
        if any(f.pk is None for f in novas_folhas):
            folhas = {(f.cliente_id, f.competencia, f.tipo): f
                      for f in Folha.objects.all()}
    for (cliente_id, competencia, tipo, emp_id), itens in grupos.items():
        folha = folhas[(cliente_id, competencia, tipo)]
        if (folha.pk, emp_id) in holerites_existentes:
            rel.conta("holerites_existentes")
            continue
        holerites_existentes.add((folha.pk, emp_id))
        lista, proventos, descontos = [], Decimal("0"), Decimal("0")
        for linha, empregado, valor in itens:
            nome, prov_desc = verbas.get(
                (inteiro(linha.get("codi_emp")), inteiro(linha.get("i_eventos"))),
                verbas.get((None, inteiro(linha.get("i_eventos"))),
                           ("", texto(linha.get("prov_desc")).upper())))
            item = {"codigo": inteiro(linha.get("i_eventos")),
                    "descricao": nome or f"Evento {linha.get('i_eventos')} do Domínio",
                    "referencia": str(decimal_(linha.get("valor_inf")) or 0),
                    "provento": "0.00", "desconto": "0.00"}
            if prov_desc == "P":
                item["provento"] = str(valor)
                proventos += valor
            elif prov_desc == "D":
                item["desconto"] = str(valor)
                descontos += valor
            else:
                item["informativo"] = str(valor)
                rel.conta("holerite_itens_informativos")
            lista.append(item)
        novos_holerites.append(Holerite(
            folha=folha, empregado_id=emp_id, itens=lista,
            proventos=proventos, descontos=descontos,
            liquido=proventos - descontos,
            memoria=[{"origem": "DOMINIO", "importado": True,
                      "bases": "não importadas (focalculosbases sem de-para)"}]))
        rel.conta("holerites_criados")
        if len(novos_holerites) >= LOTE:
            Holerite.objects.bulk_create(novos_holerites, batch_size=LOTE)
            novos_holerites = []
    if novos_holerites:
        Holerite.objects.bulk_create(novos_holerites, batch_size=LOTE)


def _ferias(diretorio, rel, clientes, empregados):
    from folha.models import Ferias

    linhas = ler_jsonl(diretorio, "FOFERIAS_GOZO")
    if linhas is None:
        rel.conta("arquivo_ausente_foferias_gozo")
        return
    existentes = {(f.empregado_id, f.aquisitivo_inicio, f.gozo_inicio)
                  for f in Ferias.objects.all()}
    novas = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_foferias_gozo")
            continue
        rel.conta("linhas_foferias_gozo")
        if _dono(linha, clientes, rel, "ferias", campo="CODI_EMP") is None:
            continue
        empregado = empregados.get((inteiro(linha.get("CODI_EMP")),
                                    inteiro(linha.get("I_EMPREGADOS"))))
        aquisitivo_inicio = data_iso(linha.get("INICIO_AQUISITIVO"))
        aquisitivo_fim = data_iso(linha.get("FIM_AQUISITIVO"))
        gozo_inicio = data_iso(linha.get("GOZO_INICIO"))
        gozo_fim = data_iso(linha.get("GOZO_FIM"))
        if empregado is None:
            rel.erro("ferias_empregado_nao_importado")
            continue
        if not all([aquisitivo_inicio, aquisitivo_fim, gozo_inicio]):
            rel.erro("ferias_sem_periodos_completos")
            continue
        chave = (empregado.pk, aquisitivo_inicio, gozo_inicio)
        if chave in existentes:
            rel.conta("ferias_existentes")
            continue
        existentes.add(chave)
        dias = (gozo_fim - gozo_inicio).days + 1 if gozo_fim and gozo_fim >= gozo_inicio else 30
        abono_inicio, abono_fim = data_iso(linha.get("ABONO_INICIO")), data_iso(linha.get("ABONO_FIM"))
        abono = (abono_fim - abono_inicio).days + 1 if abono_inicio and abono_fim \
            and abono_fim >= abono_inicio else 0
        novas.append(Ferias(
            empregado=empregado, aquisitivo_inicio=aquisitivo_inicio,
            aquisitivo_fim=aquisitivo_fim, gozo_inicio=gozo_inicio,
            dias=min(dias, 60), abono_dias=min(abono, 30),
            adiantar_13=_sim(linha.get("PAGA_AD13")),
            valores={"origem": "DOMINIO", "importada": True,
                     "data_pagto": texto(linha.get("DATA_PAGTO")) or None}))
        rel.conta("ferias_criadas")
        if len(novas) >= LOTE:
            Ferias.objects.bulk_create(novas, batch_size=LOTE)
            novas = []
    if novas:
        Ferias.objects.bulk_create(novas, batch_size=LOTE)


def _arquivados(diretorio, rel):
    """Histórico de folha sem model/de-para: contado e arquivado no JSONL."""
    for tabela, rotulo in (
            ("focalculos", "calculos_arquivados_cabecalho_sem_competencia"),
            ("focalculosbases", "bases_arquivadas_i_cadbases_sem_de_para"),
            ("FOFERIAS_AQUISITIVOS", "ferias_aquisitivos_arquivados_sem_gozo"),
            ("FOAFASTAMENTOS", "afastamentos_arquivados_sem_model"),
            ("foguiainss", "guias_inss_arquivadas_sem_model"),
            ("fofgtsfilial", "guias_fgts_arquivadas_sem_model"),
            ("foguiagrfc", "guias_grfc_arquivadas_sem_model")):
        linhas = ler_jsonl(diretorio, tabela)
        if linhas is None:
            rel.conta(f"arquivo_ausente_{tabela.lower()}")
            continue
        for linha in linhas:
            if not linha.get("__erro_json__"):
                rel.conta(rotulo)


def importar(diretorio, rel):
    clientes = clientes_por_codigo()
    demissoes = _demissoes(diretorio, rel)
    empregados = _empregados(diretorio, rel, clientes, demissoes)
    _dependentes(diretorio, rel, clientes, empregados)
    verbas = _verbas(diretorio, rel)
    _holerites(diretorio, rel, clientes, empregados, verbas)
    _ferias(diretorio, rel, clientes, empregados)
    _arquivados(diretorio, rel)
