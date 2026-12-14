"""Importação do histórico de honorários a partir do relatório "Relação de Recebimentos" do Domínio (PDF).

O relatório traz só o que foi recebido. Para cada cliente o sistema:
- cria (ou dá baixa) nos honorários de cada competência listada, com data e valor recebidos;
- se o cliente não tem contrato, cria um com o valor mais frequente (para os próximos meses saírem sozinhos);
- opcionalmente cria "em aberto" os meses sem recebimento entre o primeiro mês do cliente e o último mês do relatório.
Nada é duplicado: competência que já tem honorário pago fica como está.
"""
import io
import re
import unicodedata
from collections import Counter
from datetime import date
from decimal import Decimal

from django.db import transaction

from .models import Cliente, Cobranca, Contrato

TAMANHO_MAXIMO = 20 * 1024 * 1024
LINHA = re.compile(
    r"(\d{2})/(\d{4}) (\d+) (\d+)/(\d+) (\d{2}/\d{2}/\d{4}) ([\d.,]+) ([\d.,]+) ([\d.,]+) (?:(\d{2}/\d{2}/\d{4}) )?"
    r"([\d.,]+) ([\d.,]+) ([\d.,]+) ([\d.,]+)$")
CLIENTE = re.compile(r"Cliente:\s*(\d+)\s+Nome:\s*(.+)$")
TERMOS_IGNORADOS = {"LTDA", "ME", "EPP", "EIRELI", "EIRE", "S", "A", "SA", "SS", "DE", "DA", "DO", "DOS", "DAS", "E",
                    "COMERCIO", "SOCIEDADE", "INDIVIDUAL", "LT", "LTD"}


class ArquivoInvalido(Exception):
    pass


def _dec(v):
    return Decimal(v.replace(".", "").replace(",", "."))


def _data(v):
    d, m, a = v.split("/")
    return date(int(a), int(m), int(d))


def ler(conteudo):
    """Bytes do PDF → lista de {codigo, nome, parcelas[]}."""
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ArquivoInvalido("Arquivo grande demais.")
    if not conteudo.startswith(b"%PDF"):
        raise ArquivoInvalido("Envie o PDF da 'Relação de Recebimentos' do Domínio.")
    try:
        from pypdf import PdfReader
        texto = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(conteudo)).pages)
    except Exception as e:  # PDF corrompido ou protegido
        raise ArquivoInvalido(f"Não consegui ler o PDF ({e.__class__.__name__}).")
    if "RELAÇÃO DE RECEBIMENTOS" not in texto.upper():
        raise ArquivoInvalido("Este PDF não parece a 'Relação de Recebimentos' do Domínio.")
    clientes, atual, nao_lidas = [], None, []
    for linha in texto.splitlines():
        linha = linha.strip()
        m = CLIENTE.match(linha)
        if m:
            atual = {"codigo": int(m[1]), "nome": m[2].strip(), "parcelas": []}
            clientes.append(atual)
            continue
        m = LINHA.match(linha)
        if m and atual is not None:
            atual["parcelas"].append({
                "competencia": date(int(m[2]), int(m[1]), 1), "sequencial": m[3], "vencimento": _data(m[6]),
                "valor": _dec(m[9]), "recebido_em": _data(m[10]) if m[10] else None,
                "juros": _dec(m[11]), "desconto": _dec(m[12]), "retencao": _dec(m[13]), "recebido": _dec(m[14]),
            })
        elif re.match(r"\d{2}/\d{4} \d+ ", linha):
            nao_lidas.append(linha)
    if not clientes:
        raise ArquivoInvalido("Não encontrei clientes no relatório.")
    return {"clientes": clientes, "nao_lidas": nao_lidas}


def _normalizar(nome):
    nome = unicodedata.normalize("NFKD", nome or "").encode("ascii", "ignore").decode().upper()
    palavras = re.findall(r"[A-Z0-9]+", nome)
    return [p for p in palavras if p not in TERMOS_IGNORADOS and not p.isdigit()]


def _parecido(a, b):
    """Semelhança entre nomes (0 a 1). O Domínio corta o nome em 40 letras, então compara pelo começo."""
    pa, pb = _normalizar(a), _normalizar(b)
    if not pa or not pb:
        return 0
    n = min(len(pa), len(pb))
    if pa[:n] == pb[:n]:
        return 1.0
    comuns = len(set(pa) & set(pb))
    return comuns / max(len(set(pa)), len(set(pb)))


def casar(clientes_relatorio):
    """Acha o cliente do sistema: código do Domínio (guardado nas observações) + nome; senão só pelo nome."""
    cadastro = list(Cliente.objects.all())
    por_codigo = {}
    for c in cadastro:
        m = re.search(r"C[óo]digo:?\s*(\d+)", c.observacoes or "")
        if m:
            por_codigo.setdefault(int(m[1]), c)
    for item in clientes_relatorio:
        c = por_codigo.get(item["codigo"])
        if c and max(_parecido(item["nome"], c.nome), _parecido(item["nome"], c.nome_fantasia)) >= 0.5:
            item["cliente"], item["como"] = c, "código e nome"
            continue
        notas = sorted(((max(_parecido(item["nome"], x.nome), _parecido(item["nome"], x.nome_fantasia)), x)
                        for x in cadastro), key=lambda t: -t[0])
        if notas and notas[0][0] >= 0.75 and (len(notas) == 1 or notas[1][0] < notas[0][0]):
            item["cliente"], item["como"] = notas[0][1], "nome"
        else:
            item["cliente"], item["como"] = None, ""
    return clientes_relatorio


def _somar_meses(d, n):
    t = d.year * 12 + d.month - 1 + n
    return date(t // 12, t % 12 + 1, 1)


def _vencimento_para(competencia, parcelas):
    """Repete o padrão do cliente: quantos meses depois da competência e em que dia vence."""
    padrao = Counter(((p["vencimento"].year * 12 + p["vencimento"].month) - (p["competencia"].year * 12 + p["competencia"].month),
                      p["vencimento"].day) for p in parcelas).most_common(1)[0][0]
    mes = _somar_meses(competencia, padrao[0])
    import calendar
    return mes.replace(day=min(padrao[1], calendar.monthrange(mes.year, mes.month)[1]))


def importar(dados, escolhas, usuario=None, simular=False):
    """escolhas = {indice: {"cliente": id|None, "abertos": bool}}. Devolve o resumo."""
    resumo = {"linhas": [], "totais": Counter()}

    class _Desfazer(Exception):
        pass

    try:
        with transaction.atomic():
            _importar(dados, escolhas, usuario, resumo)
            if simular:
                raise _Desfazer
    except _Desfazer:
        pass
    return resumo


def _importar(dados, escolhas, usuario, resumo):
    clientes = dados["clientes"]
    todas = [p["competencia"] for item in clientes for p in item["parcelas"]]
    ultimo_geral = Counter(max(p["competencia"] for p in item["parcelas"]) for item in clientes if item["parcelas"])
    ultimo_mes = ultimo_geral.most_common(1)[0][0] if ultimo_geral else (max(todas) if todas else None)
    for i, item in enumerate(clientes):
        esc = escolhas.get(i, {})
        cliente = Cliente.objects.filter(pk=esc.get("cliente")).first() if esc.get("cliente") else None
        linha = {"indice": i, "codigo": item["codigo"], "nome": item["nome"], "cliente": cliente,
                 "pagos": 0, "baixados": 0, "existentes": 0, "abertos": 0, "contrato_criado": False,
                 "recebido": Decimal("0"), "em_aberto": Decimal("0"), "meses_sem": []}
        resumo["linhas"].append(linha)
        parcelas = item["parcelas"]
        if not cliente or not parcelas:
            resumo["totais"]["ignorados"] += 1
            continue
        valores = Counter(p["valor"] for p in parcelas)
        valor_usual = valores.most_common(1)[0][0]
        contrato = cliente.contratos.filter(ativo=True).order_by("pk").first()
        if not contrato:
            contrato = Contrato.objects.create(
                cliente=cliente, valor_mensal=valor_usual,
                dia_vencimento=Counter(p["vencimento"].day for p in parcelas).most_common(1)[0][0],
                data_inicio=min(p["competencia"] for p in parcelas), indice_reajuste="NENHUM", cobra_13=False,
                forma_pagamento="MANUAL",
                # cliente que sumiu do relatório e não terá meses em aberto: contrato fica inativo (não gera cobrança nova)
                ativo=bool(esc.get("abertos")) or max(p["competencia"] for p in parcelas) >= (ultimo_mes or date.min),
            )
            linha["contrato_criado"] = True
            resumo["totais"]["contratos"] += 1
        competencias = set()
        # numa mesma competência, a parcela mais próxima do valor usual é a mensalidade; as outras são serviços avulsos
        mensal_da_comp = {}
        for p in parcelas:
            atual = mensal_da_comp.get(p["competencia"])
            if atual is None or abs(p["valor"] - valor_usual) < abs(atual["valor"] - valor_usual):
                mensal_da_comp[p["competencia"]] = p
        for p in sorted(parcelas, key=lambda p: (p["competencia"], p["sequencial"])):
            competencias.add(p["competencia"])
            mensal = mensal_da_comp[p["competencia"]] is p
            marca = f"sequencial {p['sequencial']})"
            obs = f"Importado do Domínio (Relação de Recebimentos, {marca}."
            if p["juros"] or p["desconto"] or p["retencao"]:
                obs += f" Juros/multa {p['juros']}, desconto {p['desconto']}, retenção {p['retencao']}."
            if Cobranca.objects.filter(cliente=cliente, observacoes__contains=marca).exists():
                linha["existentes"] += 1
                continue
            existente = None
            if mensal:
                existente = Cobranca.objects.filter(cliente=cliente, competencia=p["competencia"], tipo="MENSAL") \
                    .exclude(status=Cobranca.CANCELADA).first()
            if existente and existente.status == Cobranca.PAGA:
                linha["existentes"] += 1
                continue
            if existente:
                cob = existente
                linha["baixados"] += 1
            else:
                cob = Cobranca(cliente=cliente, contrato=contrato if mensal else None,
                               tipo="MENSAL" if mensal else "AVULSO", competencia=p["competencia"],
                               descricao=(f"{contrato.descricao} — {p['competencia']:%m/%Y}" if mensal
                                          else f"Serviço avulso — {p['competencia']:%m/%Y}"),
                               valor=p["valor"], vencimento=p["vencimento"], criado_por=usuario)
                linha["pagos"] += 1
            cob.observacoes = (cob.observacoes + "\n" + obs).strip()
            cob.save()
            if p["recebido_em"]:
                cob.registrar_pagamento(p["recebido_em"], p["recebido"], "OUTRO", usuario)
                linha["recebido"] += p["recebido"]
        # meses sem recebimento entre o primeiro mês do cliente e o último mês do relatório
        mes = min(competencias)
        while ultimo_mes and mes <= ultimo_mes:
            if mes not in competencias:
                linha["meses_sem"].append(mes)
            mes = _somar_meses(mes, 1)
        if esc.get("abertos"):
            for mes in linha["meses_sem"]:
                if Cobranca.objects.filter(cliente=cliente, competencia=mes, tipo="MENSAL").exclude(
                        status=Cobranca.CANCELADA).exists():
                    continue
                Cobranca.objects.create(
                    cliente=cliente, contrato=contrato, tipo="MENSAL", competencia=mes,
                    descricao=f"{contrato.descricao} — {mes:%m/%Y}", valor=contrato.valor_mensal,
                    vencimento=_vencimento_para(mes, parcelas), criado_por=usuario,
                    observacoes="Criado na importação do Domínio: mês sem recebimento no relatório.")
                linha["abertos"] += 1
                linha["em_aberto"] += contrato.valor_mensal
        for k in ("pagos", "baixados", "existentes", "abertos"):
            resumo["totais"][k] += linha[k]
        resumo["totais"]["recebido"] += linha["recebido"]
        resumo["totais"]["em_aberto"] += linha["em_aberto"]
