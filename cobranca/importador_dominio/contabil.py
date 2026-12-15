"""Etapa contábil: ctcontas/cthispad/ctlancto -> Conta/HistoricoPadrao/Lancamento.

Decisões (ver IMPORTADOR-ETAPAS-C.md):
- Conta pendurada no cliente dono (codi_emp); reduzido = codi_cta e
  codigo = clas_cta preservados. Classificação duplicada dentro do cliente
  (existe no backup) ganha sufixo "-<codi_cta>" em todas as duplicadas para
  respeitar o unique (cliente, codigo) sem perder nenhuma conta.
- Natureza ECD derivada do 1º dígito da classificação (1 ativo, 2 passivo,
  3/4 resultado, 5 compensação, demais outras); grupo_dre fica vazio
  (grdre_cta não tem de-para conhecido) e papel só por nome exato único.
- Lançamento: agrupado por (empresa, codi_lote) — cada lote é um
  lançamento; linha com débito+crédito vira 2 partidas e linha de um
  lado só (composto) vira 1 partida, com balanceamento D=C do grupo. Gravação em lote equivalente a contabil.services.lancar()
  (mesmas validações de D=C, conta analítica do cliente, período fechado e
  data futura), sem LogContabil por lançamento (auditoria = origem_ref).
  Diferenças documentadas: conta hoje inativa aceita lançamento histórico
  (senão o histórico se perde) e numero preserva nume_lan quando livre.
  Divergente (valor <= 0, conta ausente/sintética/conflitante, mesma conta
  no débito e no crédito) não importa: vira contador de erro agregado.
- Fechamento não é criado (travaria o próprio histórico); fechamento já
  existente é respeitado. Saldos são calculados das partidas (não há
  tabela de saldos na origem).
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Max
from django.utils import timezone

from .base import (clientes_por_codigo, decimal_, empresa_importavel, inteiro,
                   ler_jsonl, normalizar_nome, texto, data_iso)

LOTE = 500
NATUREZA_POR_DIGITO = {"1": "01", "2": "02", "3": "04", "4": "04", "5": "05"}
PAPEIS_POR_NOME = {
    "CAIXA": "CAIXA", "CAIXA GERAL": "CAIXA",
    "CLIENTES": "CLIENTES", "DUPLICATAS A RECEBER": "CLIENTES",
    "FORNECEDORES": "FORNECEDORES",
    "ESTOQUE": "ESTOQUE", "ESTOQUE DE MERCADORIAS": "ESTOQUE",
    "RECEITA DE VENDAS": "RECEITA_VENDAS", "VENDAS DE MERCADORIAS": "RECEITA_VENDAS",
    "RECEITA DE SERVICOS": "RECEITA_SERVICOS",
    "LUCROS ACUMULADOS": "LUCROS_ACUMULADOS",
    "PREJUIZOS ACUMULADOS": "PREJUIZOS_ACUMULADOS",
}


def _dono(linha, clientes, rel, rotulo):
    codigo = inteiro(linha.get("codi_emp"))
    if not empresa_importavel(codigo):
        rel.conta(f"{rotulo}_excluidos_modelo_ou_escritorio")
        return None
    cliente = clientes.get(codigo)
    if cliente is None:
        rel.conta(f"{rotulo}_sem_cliente_importado")
    return cliente


def _contas(diretorio, rel, clientes):
    """Devolve {(cliente_id, reduzido): Conta} utilizáveis p/ lançamento.

    Conta existente com mesmo reduzido mas classificação/nome divergentes
    fica fora do mapa (conflitante): lançamento que a usa não importa,
    para não contabilizar na conta errada.
    """
    from contabil.models import Conta

    linhas = ler_jsonl(diretorio, "ctcontas")
    if linhas is None:
        rel.conta("arquivo_ausente_ctcontas")
        return {}
    registros = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_ctcontas")
            continue
        rel.conta("linhas_ctcontas")
        cliente = _dono(linha, clientes, rel, "contas")
        if cliente is None:
            continue
        reduzido = inteiro(linha.get("codi_cta"))
        clas = texto(linha.get("clas_cta"), 30)
        nome = texto(linha.get("nome_cta"), 150)
        if reduzido is None or reduzido <= 0 or not clas or not nome:
            rel.erro("conta_sem_reduzido_classificacao_ou_nome")
            continue
        registros.append((cliente, reduzido, clas, nome, linha))

    # classificação duplicada no cliente: sufixo determinístico em todas
    from collections import Counter
    repetidas = Counter((c.pk, clas) for c, _r, clas, _n, _l in registros)
    existentes = {(c.cliente_id, c.reduzido): c for c in Conta.objects.all()}
    codigos_existentes = {(c.cliente_id, c.codigo) for c in existentes.values()}
    papeis_existentes = {(c.cliente_id, c.papel) for c in existentes.values() if c.papel}
    candidatos_papel = Counter()
    for cliente, _r, _clas, nome, linha in registros:
        papel = PAPEIS_POR_NOME.get(normalizar_nome(nome))
        if papel and texto(linha.get("tipo_cta")).upper() != "S":
            candidatos_papel[(cliente.pk, papel)] += 1

    mapa, novas, vistos = {}, [], set()
    for cliente, reduzido, clas, nome, linha in registros:
        chave = (cliente.pk, reduzido)
        if chave in vistos:
            rel.erro("conta_reduzido_duplicado_na_origem")
            continue
        vistos.add(chave)
        codigo = f"{clas}-{reduzido}" if repetidas[(cliente.pk, clas)] > 1 else clas
        if codigo != clas:
            rel.conta("contas_classificacao_duplicada_com_sufixo")
        atual = existentes.get(chave)
        if atual is not None:
            if atual.codigo == codigo and normalizar_nome(atual.nome) == normalizar_nome(nome):
                rel.conta("contas_existentes")
                mapa[chave] = atual
            else:
                rel.erro("conta_existente_conflitante_mesmo_reduzido")
            continue
        if (cliente.pk, codigo) in codigos_existentes:
            rel.erro("conta_codigo_ja_usado_por_outro_reduzido")
            continue
        codigos_existentes.add((cliente.pk, codigo))
        sintetica = texto(linha.get("tipo_cta")).upper() == "S"
        papel = ""
        candidato = PAPEIS_POR_NOME.get(normalizar_nome(nome))
        if (candidato and not sintetica
                and candidatos_papel[(cliente.pk, candidato)] == 1
                and (cliente.pk, candidato) not in papeis_existentes):
            papel = candidato
            papeis_existentes.add((cliente.pk, candidato))
            rel.conta("contas_papel_atribuido_por_nome_exato")
        if linha.get("grdre_cta") is not None:
            rel.conta("contas_grdre_arquivado_sem_de_para")
        conta = Conta(
            cliente=cliente, codigo=codigo, reduzido=reduzido, nome=nome,
            natureza=NATUREZA_POR_DIGITO.get(clas[:1], "09"),
            sintetica=sintetica, grupo_dre="", papel=papel,
            ativa=texto(linha.get("SITUACAO_CTA")).upper() != "I")
        novas.append(conta)
        mapa[chave] = conta
        rel.conta("contas_criadas")
        if not conta.ativa:
            rel.conta("contas_criadas_inativas")
        if len(novas) >= LOTE:
            Conta.objects.bulk_create(novas, batch_size=LOTE)
            novas = []
    if novas:
        Conta.objects.bulk_create(novas, batch_size=LOTE)
    # bulk_create pode não preencher pk em alguns bancos: recarrega o mapa
    if any(c.pk is None for c in mapa.values()):
        mapa = {(c.cliente_id, c.reduzido): c
                for c in Conta.objects.filter(
                    cliente_id__in={cid for cid, _r in mapa})}
    return mapa


def _historicos(diretorio, rel, clientes):
    from contabil.models import HistoricoPadrao

    linhas = ler_jsonl(diretorio, "cthispad")
    descricoes = {}
    if linhas is None:
        rel.conta("arquivo_ausente_cthispad")
        return descricoes
    existentes = {(h.cliente_id, h.codigo): h for h in HistoricoPadrao.objects.all()}
    novos = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_cthispad")
            continue
        rel.conta("linhas_cthispad")
        cliente = _dono(linha, clientes, rel, "historicos")
        if cliente is None:
            continue
        codigo = inteiro(linha.get("codi_his"))
        descricao = texto(linha.get("desc_his"), 200)
        if codigo is None or codigo <= 0 or not descricao:
            rel.erro("historico_sem_codigo_ou_descricao")
            continue
        descricoes[(cliente.pk, codigo)] = descricao
        chave = (cliente.pk, codigo)
        if chave in existentes:
            rel.conta("historicos_existentes")
            continue
        existentes[chave] = None
        novos.append(HistoricoPadrao(cliente=cliente, codigo=codigo, texto=descricao))
        rel.conta("historicos_criados")
        if len(novos) >= LOTE:
            HistoricoPadrao.objects.bulk_create(novos, batch_size=LOTE)
            novos = []
    if novos:
        HistoricoPadrao.objects.bulk_create(novos, batch_size=LOTE)
    return descricoes


def _lancamentos(diretorio, rel, clientes, contas, descricoes):
    """Agrupa ctlancto por (empresa, codi_lote): cada lote é um lançamento.

    Linha com débito+crédito vira 2 partidas; linha de um lado só
    (lançamento composto: 1 débito x vários créditos ou vice-versa)
    vira 1 partida. Na carga de teste são 938 compostos (3.151 linhas,
    R$ 50.228.216,74 por lado, todos balanceados) — importar linha a
    linha perderia esse histórico e quebraria o balancete.
    """
    from collections import defaultdict

    from contabil.models import Fechamento, Lancamento, Partida

    linhas = ler_jsonl(diretorio, "ctlancto")
    if linhas is None:
        rel.conta("arquivo_ausente_ctlancto")
        return
    refs = set(Lancamento.objects.filter(origem="IMPORTACAO")
               .values_list("cliente_id", "origem_ref"))
    numeros = {}
    for cliente_id, maior in Lancamento.objects.values("cliente_id").annotate(
            m=Max("numero")).values_list("cliente_id", "m"):
        numeros[cliente_id] = maior or 0
    usados = set(Lancamento.objects.values_list("cliente_id", "numero"))
    fechamentos = {f.cliente_id: f.fechado_ate for f in Fechamento.objects.all()}
    limite_futuro = timezone.localdate() + timedelta(days=366)

    # 1ª passada (streaming): guarda só o mínimo por linha, agrupado
    grupos = defaultdict(list)  # (cliente_id, codi_emp, lote|nume) -> [tuplas]
    donos = {}
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro("json_invalido_ctlancto")
            continue
        rel.conta("linhas_ctlancto")
        cliente = _dono(linha, clientes, rel, "lancamentos")
        if cliente is None:
            continue
        nume = inteiro(linha.get("nume_lan"))
        if nume is None:
            rel.erro("lancamento_sem_nume_lan")
            continue
        lote = inteiro(linha.get("codi_lote"))
        chave_lote = f"L{lote}" if lote else str(nume)
        chave = (cliente.pk, inteiro(linha.get("codi_emp")), chave_lote)
        donos[chave] = cliente
        grupos[chave].append((
            nume, data_iso(linha.get("data_lan")),
            inteiro(linha.get("cdeb_lan")), inteiro(linha.get("ccre_lan")),
            decimal_(linha.get("vlor_lan")),
            texto(linha.get("chis_lan"), 300),
            texto(linha.get("ndoc_lan"), 60),
            inteiro(linha.get("codi_his"))))

    pendentes = []  # (lancamento, [(conta, tipo, valor), ...])

    def gravar():
        if not pendentes:
            return
        Lancamento.objects.bulk_create([p[0] for p in pendentes], batch_size=LOTE)
        if any(p[0].pk is None for p in pendentes):
            por_ref = {(l.cliente_id, l.origem_ref): l for l in Lancamento.objects.filter(
                origem="IMPORTACAO",
                origem_ref__in=[p[0].origem_ref for p in pendentes])}
            for lanc, *_ in pendentes:
                lanc.pk = por_ref[(lanc.cliente_id, lanc.origem_ref)].pk
        partidas = []
        for lanc, itens in pendentes:
            for conta, tipo, valor in itens:
                partidas.append(Partida(lancamento_id=lanc.pk, conta_id=conta.pk,
                                        tipo=tipo, valor=valor))
        Partida.objects.bulk_create(partidas, batch_size=LOTE)
        pendentes.clear()

    for chave in sorted(grupos, key=lambda c: (c[1], min(t[0] for t in grupos[c]))):
        cliente = donos[chave]
        itens_linhas = sorted(grupos[chave])
        ref = f"DOMINIO:CTLANCTO:{chave[1]}:{chave[2]}"
        if (cliente.pk, ref) in refs:
            rel.conta("lancamentos_existentes")
            continue
        composto = len(itens_linhas) > 1 or any(
            not d or not c for _n, _dt, d, c, *_ in itens_linhas)
        partidas, soma_d, soma_c, motivo = [], Decimal("0"), Decimal("0"), None
        for _nume, _data, deb, cre, valor, _his, _doc, _cod_his in itens_linhas:
            if valor is None or valor <= 0:
                motivo = "lancamento_divergente_valor_nao_positivo"
                break
            valor = valor.quantize(Decimal("0.01"))
            for reduzido, tipo in ((deb, "D"), (cre, "C")):
                if not reduzido:
                    continue
                conta = contas.get((cliente.pk, reduzido))
                if conta is None:
                    motivo = "lancamento_conta_ausente_ou_conflitante"
                    break
                if conta.sintetica:
                    motivo = "lancamento_conta_sintetica"
                    break
                partidas.append((conta, tipo, valor))
                if tipo == "D":
                    soma_d += valor
                else:
                    soma_c += valor
            if motivo:
                break
        if motivo is None and len(partidas) == 2 and soma_d == soma_c \
                and partidas[0][0].pk == partidas[1][0].pk:
            motivo = "lancamento_divergente_mesma_conta_debito_credito"
        if motivo is None and (not partidas or soma_d != soma_c):
            motivo = "lancamento_divergente_desbalanceado"
        if motivo:
            rel.erro(motivo)
            if composto:
                rel.conta("linhas_lancamento_composto_barradas", len(itens_linhas))
            continue
        datas = [t[1] for t in itens_linhas if t[1] is not None]
        data = min(datas) if datas else None
        if len(set(datas)) > 1:
            rel.conta("lancamentos_compostos_datas_multiplas_usada_menor")
        if data is None or data > limite_futuro:
            rel.erro("lancamento_data_invalida_ou_futura")
            continue
        if cliente.pk in fechamentos and data <= fechamentos[cliente.pk]:
            rel.erro("lancamento_periodo_fechado")
            continue
        if any(not conta.ativa for conta, _t, _v in partidas):
            rel.conta("lancamentos_com_conta_hoje_inativa")
        historicos = []
        for t in itens_linhas:
            his = t[5] or descricoes.get((cliente.pk, t[7]), "")
            if his and his not in historicos:
                historicos.append(his)
        historico = " | ".join(historicos)[:300] \
            or "Lançamento importado do Domínio"
        nume = itens_linhas[0][0]
        if nume > 0 and (cliente.pk, nume) not in usados:
            numero = nume
        else:
            numeros[cliente.pk] = numeros.get(cliente.pk, 0) + 1
            while (cliente.pk, numeros[cliente.pk]) in usados:
                numeros[cliente.pk] += 1
            numero = numeros[cliente.pk]
            rel.conta("lancamentos_numero_renumerado")
        usados.add((cliente.pk, numero))
        numeros[cliente.pk] = max(numeros.get(cliente.pk, 0), numero)
        refs.add((cliente.pk, ref))
        pendentes.append((Lancamento(
            cliente=cliente, numero=numero, data=data, historico=historico,
            documento=itens_linhas[0][6], origem="IMPORTACAO",
            origem_ref=ref), partidas))
        rel.conta("lancamentos_criados")
        rel.conta("partidas_criadas", len(partidas))
        if composto:
            rel.conta("lancamentos_compostos_criados")
            rel.conta("linhas_lancamento_composto", len(itens_linhas))
        if len(pendentes) >= LOTE:
            gravar()
    gravar()


def _arquivados(diretorio, rel):
    """Tabelas contábeis sem model destino: só contadas, ficam no JSONL."""
    for tabela in ("ctlanctolote", "ctlanctopadrao", "ctccusto"):
        linhas = ler_jsonl(diretorio, tabela)
        if linhas is None:
            rel.conta(f"arquivo_ausente_{tabela}")
            continue
        for linha in linhas:
            if not linha.get("__erro_json__"):
                rel.conta(f"{tabela}_arquivados_sem_model_destino")


def importar(diretorio, rel):
    clientes = clientes_por_codigo()
    contas = _contas(diretorio, rel, clientes)
    descricoes = _historicos(diretorio, rel, clientes)
    _lancamentos(diretorio, rel, clientes, contas, descricoes)
    _arquivados(diretorio, rel)
