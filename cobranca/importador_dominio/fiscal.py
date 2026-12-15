"""Etapa fiscal: apuração Simples do Domínio -> ReceitaMensal/Apuracao/PerfilFiscal.

Decisões (ver IMPORTADOR-ETAPAS-C.md):
- Fonte importável é efsdoimp_simples_nacional: anexo (1-5) vira tipo
  SN_I..SN_V, competência é o mês de data_sim, receita é
  basen+bases+basee (base normal + substituída + excedente) e o total da
  Apuracao SIMPLES é a soma dos valores por tributo da própria origem
  (v* + ve*), sem recalcular nada. Seções/filiais da mesma
  competência/anexo são somadas; a memória guarda a origem.
- ReceitaMensal.origem="DOMINIO" (migration fiscal 0002 amplia o campo).
  Existente (cliente, competência, tipo) não é alterada.
- PerfilFiscal: anexo observado na apuração só completa o campo quando
  ele ainda está no padrão do model (SN_I/SN_III); divergência é contada.
  Regime do Cliente NÃO é tocado (continua OUTRO até o William confirmar).
- anexo=0 é a linha totalizadora da competência (na carga de teste,
  272 linhas batem centavo a centavo com a soma dos anexos 1-3 e 696
  são zeradas sem detalhe): contada e não importada, para não duplicar
  receita/DAS. Detalhe por anexo só existe de 2024 em diante.
- efsdoimp (apuração por imposto, codi_imp sem de-para extraído),
  efsaidas/efentradas (notas sem XML e sem classificação segura de
  receita; XML oficial vem da SIEG) e a receita bruta anterior (RBT12)
  são contados e arquivados no JSONL. FolhaMensal (fator R) não é
  derivada: exigiria classificar verbas/CPP, o que seria inventar.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from .base import (clientes_por_codigo, data_iso, decimal_, empresa_importavel,
                   inteiro, ler_jsonl, texto)

LOTE = 500
ANEXOS = {1: "SN_I", 2: "SN_II", 3: "SN_III", 4: "SN_IV", 5: "SN_V"}
TRIBUTOS = ("irpj", "csll", "pis", "cofins", "inss", "ipi", "icms", "iss")


def _dono(linha, clientes, rel, rotulo):
    codigo = inteiro(linha.get("codi_emp"))
    if not empresa_importavel(codigo):
        rel.conta(f"{rotulo}_excluidos_modelo_ou_escritorio")
        return None
    cliente = clientes.get(codigo)
    if cliente is None:
        rel.conta(f"{rotulo}_sem_cliente_importado")
    return cliente


def _valor(linha, campo):
    return decimal_(linha.get(campo)) or Decimal("0")


def _simples(diretorio, rel, clientes):
    from fiscal.models import Apuracao, PerfilFiscal, ReceitaMensal

    linhas = ler_jsonl(diretorio, "efsdoimp_simples_nacional")
    if linhas is None:
        rel.conta("arquivo_ausente_efsdoimp_simples_nacional")
        return
    receitas = defaultdict(Decimal)       # (cliente_id, competencia, tipo) -> valor
    totais = defaultdict(Decimal)         # (cliente_id, competencia) -> total DAS
    detalhes = defaultdict(lambda: defaultdict(Decimal))
    anexos_por_cliente = defaultdict(set)
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_efsdoimp_simples_nacional")
            continue
        rel.conta("linhas_efsdoimp_simples_nacional")
        cliente = _dono(linha, clientes, rel, "simples")
        if cliente is None:
            continue
        anexo = inteiro(linha.get("anexo"))
        if anexo == 0:
            rel.conta("simples_anexo0_totalizador_nao_importado")
            continue
        data = data_iso(linha.get("data_sim"))
        tipo = ANEXOS.get(anexo)
        if tipo is None or data is None:
            rel.erro("simples_sem_anexo_ou_competencia")
            continue
        competencia = date(data.year, data.month, 1)
        receita = _valor(linha, "basen") + _valor(linha, "bases") + _valor(linha, "basee")
        receitas[(cliente.pk, competencia, tipo)] += receita
        anexos_por_cliente[cliente.pk].add(tipo)
        for tributo in TRIBUTOS:
            valor = _valor(linha, f"v{tributo}") + _valor(linha, f"ve{tributo}")
            totais[(cliente.pk, competencia)] += valor
            detalhes[(cliente.pk, competencia)][tributo] += valor
        rel.conta("simples_linhas_aproveitadas")

    existentes = set(ReceitaMensal.objects.values_list("cliente_id", "competencia", "tipo"))
    novas = []
    for (cliente_id, competencia, tipo), valor in sorted(receitas.items()):
        if (cliente_id, competencia, tipo) in existentes:
            rel.conta("receitas_mensais_existentes")
            continue
        novas.append(ReceitaMensal(cliente_id=cliente_id, competencia=competencia,
                                   tipo=tipo, valor=valor.quantize(Decimal("0.01")),
                                   origem="DOMINIO"))
        rel.conta("receitas_mensais_criadas")
    if novas:
        ReceitaMensal.objects.bulk_create(novas, batch_size=LOTE)

    apuracoes_existentes = set(Apuracao.objects.filter(tipo="SIMPLES")
                               .values_list("cliente_id", "competencia"))
    novas = []
    for (cliente_id, competencia), total in sorted(totais.items()):
        if (cliente_id, competencia) in apuracoes_existentes:
            rel.conta("apuracoes_simples_existentes")
            continue
        novas.append(Apuracao(
            cliente_id=cliente_id, tipo="SIMPLES", competencia=competencia,
            total=total.quantize(Decimal("0.01")),
            memoria={"origem": "DOMINIO", "importada": True,
                     "tributos": {k: str(v) for k, v in
                                  sorted(detalhes[(cliente_id, competencia)].items())}}))
        rel.conta("apuracoes_simples_criadas")
    if novas:
        Apuracao.objects.bulk_create(novas, batch_size=LOTE)

    # PerfilFiscal: completa anexo ainda no padrão, nunca sobrescreve escolha
    perfis = {p.cliente_id: p for p in PerfilFiscal.objects.all()}
    atualizar = []
    for cliente_id, anexos in anexos_por_cliente.items():
        perfil = perfis.get(cliente_id)
        if perfil is None:
            perfil = PerfilFiscal(cliente_id=cliente_id)
            perfis[cliente_id] = perfil
            atualizar.append(perfil)
            rel.conta("perfis_fiscais_criados")
        mercadorias = sorted(a for a in anexos if a in ("SN_I", "SN_II"))
        servicos = sorted(a for a in anexos if a in ("SN_III", "SN_IV", "SN_V"))
        mudou = False
        if mercadorias and perfil.anexo_mercadorias == "SN_I" \
                and mercadorias[-1] != "SN_I":
            perfil.anexo_mercadorias = mercadorias[-1]
            mudou = True
        if servicos and perfil.anexo_servicos == "SN_III" and servicos[-1] != "SN_III":
            perfil.anexo_servicos = servicos[-1]
            mudou = True
        if len(mercadorias) > 1 or len(servicos) > 1:
            rel.conta("perfis_com_multiplos_anexos_conferir")
        if mudou:
            if perfil not in atualizar:
                atualizar.append(perfil)
            rel.conta("perfis_anexo_completado_da_apuracao")
    for perfil in atualizar:
        perfil.save()


def _arquivados(diretorio, rel, clientes):
    """Fiscal sem destino seguro: contado (com dono) e arquivado no JSONL."""
    for tabela, rotulo in (
            ("efsdoimp", "apuracoes_por_imposto_arquivadas_codi_imp_sem_de_para"),
            ("efsimples_nacional_receita_bruta_anterior",
             "receita_bruta_anterior_arquivada_rbt12")):
        linhas = ler_jsonl(diretorio, tabela)
        if linhas is None:
            rel.conta(f"arquivo_ausente_{tabela}")
            continue
        for linha in linhas:
            if linha.get("__erro_json__"):
                rel.erro(f"json_invalido_{tabela}")
                continue
            if _dono(linha, clientes, rel, tabela) is not None:
                rel.conta(rotulo)
    for tabela, rotulo, cancelada in (
            ("efsaidas", "notas_saida_arquivadas_sem_xml", "cancelada_sai"),
            ("efentradas", "notas_entrada_arquivadas_sem_xml", None)):
        linhas = ler_jsonl(diretorio, tabela)
        if linhas is None:
            rel.conta(f"arquivo_ausente_{tabela}")
            continue
        for linha in linhas:
            if linha.get("__erro_json__"):
                rel.erro(f"json_invalido_{tabela}")
                continue
            if _dono(linha, clientes, rel, tabela) is None:
                continue
            rel.conta(rotulo)
            if cancelada and texto(linha.get(cancelada)).upper() in {"S", "1"}:
                rel.conta("notas_saida_canceladas_arquivadas")
            if texto(linha.get("chave_nfe_sai")) or texto(linha.get("chave_nfe_ent")):
                rel.conta(f"{rotulo}_com_chave_nfe_via_sieg")


def importar(diretorio, rel):
    clientes = clientes_por_codigo()
    _simples(diretorio, rel, clientes)
    _arquivados(diretorio, rel, clientes)
    rel.conta("folha_mensal_fator_r_nao_derivada_sem_classificacao_de_verbas")
