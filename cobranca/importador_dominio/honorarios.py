"""Etapa honorários: HRCONTRATO -> Contrato; faturamento -> Cobranca.

Fontes: HRCONTRATO (contratos), HRFATURAMENTO + HRFATURAMENTO_PARCELA +
HRFATURAMENTO_PARCELA_ITEM (o que foi cobrado, item a item por evento),
HRRECEBIMENTO + HRRECEBIMENTO_ITEM (baixas), HREVENTO (descrição/tipo do
evento), HRREAJUSTE_CONTRATO (histórico de reajuste), HRCLIENTE (conferência).

Decisões (ver IMPORTADOR-ETAPAS-B.md):
- Contrato idempotente por origem_ref="DOMINIO:HRCONTRATO:<I_CONTRATO>";
  cobrança por "DOMINIO:HRITEM:<faturamento>:<parcela>:<evento>:<ocorrência>".
  Existente não é alterado (valor editado na tela não é sobrescrito).
- Contrato de R$ 1,00 (placeholder): entra com o valor do Domínio e é
  contado em contratos_valor_simbolico_1_real. A investigação agregada
  mostrou que o valor real NÃO é determinável do backup (quase não há
  faturamento desses contratos) — não inventar; William completa na tela.
- Cliente sem contrato no Domínio: nenhum contrato é criado; as cobranças
  históricas dele entram sem contrato (contrato=NULL) e ele é contado.
- Tipo da cobrança pelo evento: código 1 ou descrição começando com
  "Honorário" -> MENSAL; descrição de 13º -> "13"; resto -> AVULSO
  (mesma regra de cobranca.historico). Sem HREVENTO.jsonl, vale o código
  (1=MENSAL, 26=13, resto AVULSO).
- Segunda mensalidade do mesmo contrato/competência vira AVULSO (a
  constraint única do model), contada no relatório.
- forma_pagamento=MANUAL e indice_reajuste=NENHUM: o Domínio não diz a
  forma/índice de forma confiável aqui; MANUAL evita cobrança automática
  (Asaas) de contrato ainda não conferido, inclusive os de R$ 1.
- HRLANCAMENTO_RECEBER e conta-corrente NÃO são importados: são
  lançamentos programados/movimentos que viram faturamento — importar
  duplicaria as cobranças. Só contados, para decisão do William.
  Inclusive FIXO='S': na carga de teste (frente D) são eventos fixos
  adicionais (IRPJ/SPEED etc.), não o honorário principal — 16 dos 17
  contratos ligados já têm valor real e só 1 contrato de R$ 1,00 tem
  FIXO (evento adicional); portanto FIXO não substitui VALOR_CONTRATO.
- Mescla (--preservar-contratos): contratos/reajustes do Domínio NÃO são
  criados; cobrança MENSAL/13 liga no contrato ativo já existente do
  cliente (único, ou o mais antigo se houver vários, contado); sem
  contrato existente entra sem contrato, contada. Com --honorarios-ate
  AAAA-MM, cobrança com competência posterior ao corte não entra e é
  contada em cobrancas_fora_do_periodo_honorarios_ate.
"""
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from cobranca.models import Cobranca, Contrato, HistoricoReajuste

from .base import carregar, clientes_por_codigo, data_iso, decimal_, inteiro, texto

LOTE = 500


def _tipo_evento(codigo, descricao):
    desc = unicodedata.normalize("NFKD", descricao or "").encode("ascii", "ignore").decode().upper()
    if codigo == 1 or desc.startswith("HONORARIO"):
        return "MENSAL"
    if codigo == 26 or re.match(r"13\s*[.ºO°]?\s*(MENSALIDADE|HONORARIO|SALARIO)|DECIMO TERCEIRO", desc):
        return "13"
    return "AVULSO"


def _contratos_existentes(rel, clientes):
    """Mescla: {codigo_dominio: contrato ativo mais antigo já existente}."""
    por_cliente_pk = defaultdict(list)
    for contrato in (Contrato.objects.filter(ativo=True)
                     .order_by("data_inicio", "id")):
        por_cliente_pk[contrato.cliente_id].append(contrato)
    rel.conta("contratos_ativos_existentes_preservados",
              sum(len(v) for v in por_cliente_pk.values()))
    rel.conta("clientes_com_varios_contratos_ativos",
              sum(1 for v in por_cliente_pk.values() if len(v) > 1))
    return {codigo: por_cliente_pk[cliente.pk][0]
            for codigo, cliente in clientes.items()
            if por_cliente_pk.get(cliente.pk)}


def _contratos(diretorio, rel, clientes):
    """Importa HRCONTRATO; devolve {I_CLIENTE: Contrato} dos importados/existentes."""
    linhas = carregar(diretorio, "HRCONTRATO", rel)
    if linhas is None:
        rel.erro("hrcontrato_ausente_etapa_honorarios_parcial")
        return {}
    rel.conta("linhas_hrcontrato", len(linhas))
    existentes = {c.origem_ref: c for c in Contrato.objects.exclude(origem_ref="")}
    com_contrato_previo = set(
        Contrato.objects.filter(origem_ref="", ativo=True).values_list("cliente_id", flat=True))
    por_cliente = {}
    for linha in linhas:
        i_cliente = inteiro(linha.get("I_CLIENTE"))
        cliente = clientes.get(i_cliente)
        if cliente is None:
            rel.erro("contrato_sem_cliente_importado")
            continue
        origem_ref = f"DOMINIO:HRCONTRATO:{inteiro(linha.get('I_CONTRATO'))}"
        if origem_ref in existentes:
            por_cliente[i_cliente] = existentes[origem_ref]
            rel.conta("contratos_existentes")
            continue
        valor = decimal_(linha.get("VALOR_CONTRATO"))
        if valor is None or valor < 0:
            rel.erro("contrato_valor_invalido")
            continue
        if valor == Decimal("1.00") or valor == Decimal("1"):
            rel.conta("contratos_valor_simbolico_1_real")
        dia = inteiro(linha.get("DIA_VENCIMENTO"))
        if dia is None or not 1 <= dia <= 31:
            dia = 10
            rel.conta("contratos_dia_vencimento_invalido_usado_10")
        termino = data_iso(linha.get("DATA_TERMINO")) \
            if texto(linha.get("DEFINIR_TERMINO")).upper() == "S" else None
        cobra_13 = texto(linha.get("ADICIONAL_ANUAL")).upper() == "S"
        mes_13 = 12
        meses = re.findall(r"\d{1,2}", texto(linha.get("MESES_FATURAR_ADICIONAL")))
        if meses and 1 <= int(meses[0]) <= 12:
            mes_13 = int(meses[0])
        if cliente.pk in com_contrato_previo:
            rel.conta("contratos_cliente_ja_tinha_contrato_sem_origem_conferir")
        contrato = Contrato.objects.create(
            cliente=cliente,
            descricao=texto(linha.get("DESCRICAO"), 120) or "Honorários contábeis mensais",
            valor_mensal=valor,
            dia_vencimento=dia,
            data_inicio=data_iso(linha.get("DATA_INICIO"))
            or data_iso(linha.get("DATA_INICIO_FATURAMENTO")) or date.today(),
            data_fim=termino,
            indice_reajuste="NENHUM",
            cobra_13=cobra_13,
            mes_13=mes_13,
            forma_pagamento="MANUAL",
            ativo=termino is None,
            origem_ref=origem_ref,
        )
        existentes[origem_ref] = contrato
        por_cliente[i_cliente] = contrato
        rel.conta("contratos_criados")
    rel.conta("soma_valor_mensal_contratos_reais_inteiros",
              int(sum((c.valor_mensal for c in por_cliente.values()), Decimal("0"))))
    return por_cliente


def _reajustes(diretorio, rel, contratos_por_cliente, clientes):
    linhas = carregar(diretorio, "HRREAJUSTE_CONTRATO", rel)
    if not linhas:
        return
    por_origem = {c.origem_ref: c for c in contratos_por_cliente.values()}
    ja = {(h.contrato_id, h.data, h.valor_novo) for h in HistoricoReajuste.objects.all()}
    for linha in linhas:
        contrato = por_origem.get(f"DOMINIO:HRCONTRATO:{inteiro(linha.get('I_CONTRATO'))}")
        anterior, novo = decimal_(linha.get("VALOR_ANTERIOR_REAJUSTE")), \
            decimal_(linha.get("VALOR_NOVO_CONTRATO"))
        data = data_iso(linha.get("DATA_REAJUSTE")) or data_iso(linha.get("COMPETENCIA"))
        if contrato is None or anterior is None or novo is None or data is None or anterior == 0:
            rel.erro("reajuste_sem_contrato_ou_valores")
            continue
        if (contrato.pk, data, novo) in ja:
            rel.conta("reajustes_existentes")
            continue
        HistoricoReajuste.objects.create(
            contrato=contrato, data=data, indice="OUTRO",
            periodo="Importado do Domínio",
            percentual=((novo - anterior) / anterior * 100).quantize(Decimal("0.0001")),
            valor_anterior=anterior, valor_novo=novo)
        ja.add((contrato.pk, data, novo))
        rel.conta("reajustes_criados")


def _cobrancas(diretorio, rel, clientes, contratos_por_cliente):
    faturamentos = carregar(diretorio, "HRFATURAMENTO", rel)
    parcelas = carregar(diretorio, "HRFATURAMENTO_PARCELA", rel)
    itens = carregar(diretorio, "HRFATURAMENTO_PARCELA_ITEM", rel)
    if faturamentos is None or parcelas is None or itens is None:
        rel.conta("historico_cobrancas_nao_importado_arquivo_ausente")
        return
    eventos = {}
    for linha in carregar(diretorio, "HREVENTO", rel) or []:
        if inteiro(linha.get("CODI_EMP")) == 199:
            eventos[inteiro(linha.get("I_EVENTO"))] = texto(linha.get("DESCRICAO"))
    recebimentos = carregar(diretorio, "HRRECEBIMENTO", rel) or []
    itens_recebidos = carregar(diretorio, "HRRECEBIMENTO_ITEM", rel) or []

    fat_por_id = {inteiro(f.get("I_FATURAMENTO")): f for f in faturamentos}
    parcela_por_chave = {(inteiro(p.get("I_FATURAMENTO")), inteiro(p.get("I_PARCELA"))): p
                         for p in parcelas}
    recebimento_por_parcela = {}
    for r in recebimentos:
        chave = (inteiro(r.get("I_FATURAMENTO")), inteiro(r.get("I_PARCELA")))
        recebimento_por_parcela.setdefault(chave, []).append(r)
    recebido_por_item = defaultdict(list)
    for r in itens_recebidos:
        chave = (inteiro(r.get("I_FATURAMENTO")), inteiro(r.get("I_PARCELA")),
                 inteiro(r.get("I_EVENTO")))
        recebido_por_item[chave].append(r)

    rel.conta("linhas_faturamento", len(faturamentos))
    rel.conta("linhas_parcelas", len(parcelas))
    rel.conta("linhas_itens", len(itens))
    ja_importadas = set(Cobranca.objects.exclude(origem_ref="")
                        .values_list("origem_ref", flat=True))
    mensalidades = set(Cobranca.objects.filter(tipo__in=["MENSAL", "13"],
                                               contrato__isnull=False)
                       .exclude(status=Cobranca.CANCELADA)
                       .values_list("contrato_id", "competencia", "tipo"))
    contas = {}  # cliente_id -> conta de recebimento (regra do model)
    ocorrencias = Counter()
    novas = []

    def gravar_lote():
        if novas:
            Cobranca.objects.bulk_create(novas, batch_size=LOTE)
            novas.clear()

    for item in itens:
        i_fat = inteiro(item.get("I_FATURAMENTO"))
        i_par = inteiro(item.get("I_PARCELA"))
        i_ev = inteiro(item.get("I_EVENTO"))
        ocorrencias[(i_fat, i_par, i_ev)] += 1
        origem_ref = f"DOMINIO:HRITEM:{i_fat}:{i_par}:{i_ev}:{ocorrencias[(i_fat, i_par, i_ev)]}"
        if origem_ref in ja_importadas:
            rel.conta("cobrancas_existentes")
            continue
        fat = fat_por_id.get(i_fat)
        parcela = parcela_por_chave.get((i_fat, i_par))
        if fat is None or parcela is None:
            rel.erro("item_sem_faturamento_ou_parcela")
            continue
        i_cliente = inteiro(fat.get("I_CLIENTE"))
        cliente = clientes.get(i_cliente)
        if cliente is None:
            rel.erro("cobranca_sem_cliente_importado")
            continue
        competencia = data_iso(fat.get("COMPETENCIA"))
        vencimento = data_iso(parcela.get("VENCIMENTO"))
        valor = decimal_(item.get("VALOR"))
        if competencia is None or vencimento is None or valor is None:
            rel.erro("cobranca_sem_competencia_vencimento_ou_valor")
            continue
        competencia = competencia.replace(day=1)
        ate = rel.opcoes.get("honorarios_ate")
        if ate is not None and competencia > ate:
            rel.conta("cobrancas_fora_do_periodo_honorarios_ate")
            continue
        descricao_evento = eventos.get(i_ev, "")
        tipo = _tipo_evento(i_ev, descricao_evento)
        contrato = contratos_por_cliente.get(i_cliente) if tipo in ("MENSAL", "13") else None
        if rel.opcoes.get("preservar_contratos") and tipo in ("MENSAL", "13"):
            if contrato is not None:
                rel.conta("cobrancas_ligadas_contrato_existente")
            else:
                rel.conta("cobrancas_sem_contrato_existente")
        if contrato is not None and (contrato.pk, competencia, tipo) in mensalidades:
            tipo = "AVULSO"
            contrato = None
            rel.conta("mensalidade_repetida_virou_avulso")
        if contrato is not None:
            mensalidades.add((contrato.pk, competencia, tipo))
        if tipo == "MENSAL":
            descricao = f"Honorários contábeis mensais — {competencia:%m/%Y}"
        elif descricao_evento:
            descricao = f"{descricao_evento} — {competencia:%m/%Y}"
        else:
            descricao = f"Serviço (evento {i_ev}) — {competencia:%m/%Y}"

        status, data_pagamento, valor_pago = Cobranca.ABERTA, None, None
        baixas_item = recebido_por_item.get((i_fat, i_par, i_ev), [])
        baixas_parcela = recebimento_por_parcela.get((i_fat, i_par), [])
        if baixas_item and baixas_parcela:
            status = Cobranca.PAGA
            data_pagamento = max(filter(None, (data_iso(b.get("DATA_RECEBIMENTO"))
                                               for b in baixas_parcela)), default=None)
            valor_pago = sum((decimal_(b.get("VALOR_RECEBIDO")) or Decimal("0")
                              for b in baixas_item), Decimal("0"))
            rel.conta("cobrancas_pagas")
        elif baixas_parcela:
            status = Cobranca.PAGA
            data_pagamento = max(filter(None, (data_iso(b.get("DATA_RECEBIMENTO"))
                                               for b in baixas_parcela)), default=None)
            valor_pago = valor
            rel.conta("cobrancas_pagas_sem_item_de_recebimento")
        else:
            rel.conta("cobrancas_abertas")

        if cliente.pk not in contas:
            conta = cliente.conta_de_recebimento()
            contas[cliente.pk] = conta.pk if conta else None
        novas.append(Cobranca(
            cliente=cliente, contrato=contrato, tipo=tipo, competencia=competencia,
            descricao=descricao[:200], valor=valor, vencimento=vencimento,
            status=status, data_pagamento=data_pagamento, valor_pago=valor_pago,
            forma_recebimento="OUTRO" if status == Cobranca.PAGA else "",
            conta_recebimento_id=contas[cliente.pk],
            observacoes="Importado do Domínio (faturamento de honorários).",
            origem_ref=origem_ref))
        ja_importadas.add(origem_ref)
        rel.conta("cobrancas_criadas")
        rel.conta(f"cobrancas_criadas_{tipo.lower()}")
        if len(novas) >= LOTE:
            gravar_lote()
    gravar_lote()


def importar(diretorio, rel):
    clientes = clientes_por_codigo()
    if rel.opcoes.get("preservar_contratos"):
        contratos = _contratos_existentes(rel, clientes)
        linhas = carregar(diretorio, "HRCONTRATO", rel)
        if linhas is not None:
            rel.conta("contratos_dominio_nao_importados_preservar", len(linhas))
        reajustes = carregar(diretorio, "HRREAJUSTE_CONTRATO", rel)
        if reajustes is not None:
            rel.conta("reajustes_dominio_nao_importados_preservar", len(reajustes))
    else:
        contratos = _contratos(diretorio, rel, clientes)
        _reajustes(diretorio, rel, contratos, clientes)
    _cobrancas(diretorio, rel, clientes, contratos)

    hr = carregar(diretorio, "HRCLIENTE", rel)
    if hr is not None:
        codigos_hr = {inteiro(l.get("I_CLIENTE")) for l in hr}
        rel.conta("clientes_honorarios_sem_contrato", len(codigos_hr - set(contratos)))
    lancamentos = carregar(diretorio, "HRLANCAMENTO_RECEBER", rel)
    if lancamentos is not None:
        rel.conta("lancamentos_receber_nao_importados_decisao_pendente", len(lancamentos))
        fixos = [l for l in lancamentos
                 if texto(l.get("FIXO")).upper() == "S"]
        rel.conta("lancamentos_receber_fixo_s_nao_importados", len(fixos))
        rel.conta("lancamentos_receber_fixo_s_soma_reais_inteiros",
                  int(sum((decimal_(l.get("VALOR")) or Decimal("0")
                           for l in fixos), Decimal("0"))))
