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
CLIENTE = re.compile(r"Cliente:\s*(\d+)\s+Nome:\s*(.+)$")
TERMOS_IGNORADOS = {"LTDA", "ME", "EPP", "EIRELI", "EIRE", "S", "A", "SA", "SS", "DE", "DA", "DO", "DOS", "DAS", "E",
                    "COMERCIO", "SOCIEDADE", "INDIVIDUAL", "LT", "LTD"}


class ArquivoInvalido(Exception):
    pass


NUM = r"(-?[\d.]+,\d{2})"
PARCELA = re.compile(r"^\s*(\d{2})/(\d{4})\s+(\d+)\s+(\d+)/(\d+)\s+(\d{2}/\d{2}/\d{4})\s+" + NUM + r"\s+" + NUM
                     + r"\s+" + NUM + r"\s+(?:(\d{2}/\d{2}/\d{4})\s+)?(.*)$")
EVENTO = re.compile(r"^\s*(\d+)\s+(.+?)\s+" + NUM + r"\s+" + NUM + r"\s+" + NUM + r"\s+" + NUM + r"\s+" + NUM + r"\s*$")
SO_VALORES = re.compile(r"^\s*" + NUM + r"\s+" + NUM + r"\s+" + NUM + r"\s+" + NUM + r"\s*$")


def _dec(v):
    return Decimal(v.replace(".", "").replace(",", "."))


def _data(v):
    d, m, a = v.split("/")
    return date(int(a), int(m), int(d))


def _texto_pdf(conteudo):
    """Texto do PDF mantendo as colunas (pdftotext); sem ele, a leitura simples do pypdf."""
    import shutil
    import subprocess
    if shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-layout", "-", "-"], input=conteudo, capture_output=True, timeout=120)
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(conteudo)).pages)


def ler(conteudo):
    """Bytes do PDF → {"clientes": [{codigo, nome, parcelas[{..., eventos[]}]}], "nao_lidas": []}.

    Serve para as duas versões da Relação de Recebimentos: a resumida e a detalhada por evento
    (1 Honorários, 26 13º, EFD, SPED, certificado...). Na resumida cada parcela vira um evento sem código.
    """
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ArquivoInvalido("Arquivo grande demais.")
    if not conteudo.startswith(b"%PDF"):
        raise ArquivoInvalido("Envie o PDF da 'Relação de Recebimentos' do Domínio.")
    try:
        texto = _texto_pdf(conteudo)
    except Exception as e:  # PDF corrompido ou protegido
        raise ArquivoInvalido(f"Não consegui ler o PDF ({e.__class__.__name__}).")
    if "RELAÇÃO DE RECEBIMENTOS" not in texto.upper():
        raise ArquivoInvalido("Este PDF não parece a 'Relação de Recebimentos' do Domínio.")
    clientes, atual, parcela, nao_lidas = [], None, None, []
    for linha in texto.splitlines():
        m = CLIENTE.match(linha.strip())
        if m:
            atual = {"codigo": int(m[1]), "nome": m[2].strip(), "parcelas": []}
            clientes.append(atual)
            parcela = None
            continue
        m = PARCELA.match(linha)
        if m and atual is not None:
            parcela = {"competencia": date(int(m[2]), int(m[1]), 1), "sequencial": m[3], "vencimento": _data(m[6]),
                       "valor": _dec(m[9]), "recebido_em": _data(m[10]) if m[10] else None, "eventos": []}
            atual["parcelas"].append(parcela)
            resto = m[11]
            ev = EVENTO.match(resto)
            so = SO_VALORES.match(resto)
            if ev:
                parcela["eventos"].append(_evento(ev))
            elif so:  # relatório resumido: juros, descontos, retenções, recebido
                parcela["eventos"].append({"codigo": None, "descricao": "", "valor": parcela["valor"],
                                           "juros": _dec(so[1]), "desconto": _dec(so[2]), "retencao": _dec(so[3]),
                                           "recebido": _dec(so[4])})
            else:
                nao_lidas.append(linha.strip())
            continue
        ev = EVENTO.match(linha)
        if ev and parcela is not None and "Total" not in linha:
            parcela["eventos"].append(_evento(ev))
        elif re.match(r"^\s*\d{2}/\d{4}\s+\d+\s", linha):
            nao_lidas.append(linha.strip())
    if not clientes:
        raise ArquivoInvalido("Não encontrei clientes no relatório.")
    return {"clientes": clientes, "nao_lidas": nao_lidas}


def _evento(m):
    return {"codigo": int(m[1]), "descricao": m[2].strip(), "valor": _dec(m[3]), "juros": _dec(m[4]),
            "desconto": _dec(m[5]), "retencao": _dec(m[6]), "recebido": _dec(m[7])}


def tipo_do_evento(ev):
    """MENSAL (honorário fixo), 13 (13º) ou AVULSO (serviços)."""
    desc = unicodedata.normalize("NFKD", ev["descricao"]).encode("ascii", "ignore").decode().upper()
    if ev["codigo"] is None or ev["codigo"] == 1 or desc.startswith("HONORARIO"):
        return "MENSAL"
    if re.match(r"13\s*[.ºO°]?\s*(MENSALIDADE|HONORARIO|SALARIO)|DECIMO TERCEIRO", desc):
        return "13"
    return "AVULSO"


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
    """Acha o cliente do sistema: código do Domínio + nome; senão só pelo nome."""
    cadastro = list(Cliente.objects.all())
    por_codigo = {c.codigo: c for c in cadastro if c.codigo}
    for c in cadastro:  # cadastros antigos: código só nas observações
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


ACOES_SEM_RECEBIMENTO = [("aberto", "Em aberto"), ("pago", "Pago adiantado"), ("nada", "Não houve cobrança")]


def importar(dados, escolhas, usuario=None, simular=False):
    """escolhas = {indice: {"cliente": id|None, "meses": "aberto"|"pago"|"nada", "dezembro": bool}}."""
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


def _nova(cliente, contrato, tipo, competencia, descricao, valor, vencimento, usuario, obs):
    return Cobranca.objects.create(cliente=cliente, contrato=contrato, tipo=tipo, competencia=competencia,
                                   descricao=descricao[:200], valor=valor, vencimento=vencimento, criado_por=usuario,
                                   observacoes=obs)


def _importar(dados, escolhas, usuario, resumo):
    clientes = dados["clientes"]
    ultimos = Counter(max(p["competencia"] for p in item["parcelas"]) for item in clientes if item["parcelas"])
    ultimo_mes = ultimos.most_common(1)[0][0] if ultimos else None
    for i, item in enumerate(clientes):
        esc = escolhas.get(i, {})
        cliente = Cliente.objects.filter(pk=esc.get("cliente")).first() if esc.get("cliente") else None
        linha = {"indice": i, "codigo": item["codigo"], "nome": item["nome"], "cliente": cliente,
                 "fixos": 0, "decimo": 0, "avulsos": 0, "baixados": 0, "existentes": 0, "abertos": 0,
                 "pagos_adiantados": 0, "contrato_criado": False, "recebido": Decimal("0"), "em_aberto": Decimal("0"),
                 "meses_sem": [], "tem_dezembro": False, "servicos": Counter(), "parciais": 0}
        resumo["linhas"].append(linha)
        parcelas = item["parcelas"]
        if not cliente or not parcelas:
            resumo["totais"]["ignorados"] += 1
            continue
        fixos = [(p, e) for p in parcelas for e in p["eventos"] if tipo_do_evento(e) == "MENSAL"]
        valor_usual = Counter(e["valor"] for _, e in fixos).most_common(1)[0][0] if fixos else Decimal("0")
        meses_fixos = {p["competencia"] for p, _ in fixos}
        linha["tem_dezembro"] = any(m.month == 12 for m in meses_fixos)
        if fixos:  # meses sem honorário fixo entre o 1º mês do cliente e o último mês do relatório
            mes = min(meses_fixos)
            while ultimo_mes and mes <= ultimo_mes:
                if mes not in meses_fixos:
                    linha["meses_sem"].append(mes)
                mes = _somar_meses(mes, 1)
        acao = esc.get("meses", "aberto")
        contrato = cliente.contratos.filter(ativo=True).order_by("pk").first()
        if not contrato and fixos:
            ultimo_coberto = max(meses_fixos | (set(linha["meses_sem"]) if acao != "nada" else set()))
            contrato = Contrato.objects.create(
                cliente=cliente, valor_mensal=valor_usual,
                dia_vencimento=Counter(p["vencimento"].day for p, _ in fixos).most_common(1)[0][0],
                data_inicio=min(meses_fixos), indice_reajuste="NENHUM", cobra_13=False, forma_pagamento="MANUAL",
                # cliente que sumiu do relatório (sem meses a lançar) fica inativo: não gera cobrança nova
                ativo=bool(esc.get("dezembro")) or ultimo_coberto >= (ultimo_mes or date.min),
            )
            linha["contrato_criado"] = True
            resumo["totais"]["contratos"] += 1
        fixo_lancado = set()
        for p in sorted(parcelas, key=lambda p: (p["competencia"], int(p["sequencial"]))):
            for n, e in enumerate(p["eventos"]):
                _lancar_evento(cliente, contrato, p, n, e, usuario, linha, fixo_lancado)
        # meses sem honorário fixo no relatório
        if acao in ("aberto", "pago") and contrato:
            for mes in linha["meses_sem"]:
                if Cobranca.objects.filter(cliente=cliente, competencia=mes, tipo="MENSAL").exclude(
                        status=Cobranca.CANCELADA).exists():
                    continue
                venc = _vencimento_para(mes, [p for p, _ in fixos])
                obs = ("Pago adiantado (informado na importação do Domínio)." if acao == "pago"
                       else "Criado na importação do Domínio: mês sem recebimento no relatório.")
                cob = _nova(cliente, contrato, "MENSAL", mes, f"{contrato.descricao} — {mes:%m/%Y}",
                            contrato.valor_mensal, venc, usuario, obs)
                if acao == "pago":
                    cob.registrar_pagamento(venc, contrato.valor_mensal, "OUTRO", usuario)
                    linha["pagos_adiantados"] += 1
                else:
                    linha["abertos"] += 1
                    linha["em_aberto"] += contrato.valor_mensal
        if esc.get("dezembro") and contrato and ultimo_mes:
            dez = date(ultimo_mes.year, 12, 1)
            if not Cobranca.objects.filter(cliente=cliente, competencia=dez, tipo="MENSAL").exclude(
                    status=Cobranca.CANCELADA).exists():
                _nova(cliente, contrato, "MENSAL", dez, f"{contrato.descricao} — {dez:%m/%Y}", contrato.valor_mensal,
                      _vencimento_para(dez, [p for p, _ in fixos]), usuario, "Criado na importação do Domínio.")
                linha["abertos"] += 1
                linha["em_aberto"] += contrato.valor_mensal
        for k in ("fixos", "decimo", "avulsos", "baixados", "existentes", "abertos", "pagos_adiantados", "parciais"):
            resumo["totais"][k] += linha[k]
        resumo["totais"]["recebido"] += linha["recebido"]
        resumo["totais"]["em_aberto"] += linha["em_aberto"]
        linha["servicos"] = ", ".join(f"{d} ({q})" for d, q in linha["servicos"].most_common())


def _lancar_evento(cliente, contrato, p, n, e, usuario, linha, fixo_lancado):
    tipo = tipo_do_evento(e)
    comp = p["competencia"]
    if tipo == "MENSAL" and comp in fixo_lancado:
        tipo = "AVULSO"  # 2º honorário no mesmo mês vira avulso (a mensalidade do mês já foi lançada)
    codigo = e["codigo"] if e["codigo"] is not None else ""
    marca = f"sequencial {p['sequencial']}" + (f", evento {codigo})" if codigo != "" else ")")
    if Cobranca.objects.filter(cliente=cliente, observacoes__contains=marca).exists():
        linha["existentes"] += 1
        if tipo == "MENSAL":
            fixo_lancado.add(comp)
        return
    obs = f"Importado do Domínio (Relação de Recebimentos, {marca}."
    if e["juros"] or e["desconto"] or e["retencao"]:
        obs += f" Juros/multa {e['juros']}, desconto {e['desconto']}, retenção {e['retencao']}."
    if tipo == "MENSAL":
        fixo_lancado.add(comp)
        descricao = f"{contrato.descricao if contrato else 'Honorários contábeis mensais'} — {comp:%m/%Y}"
    elif tipo == "13":
        descricao = f"13º honorário — {e['descricao'].title()}"
    else:
        descricao = f"{(e['descricao'] or 'Serviço avulso').title()} — {comp:%m/%Y}"
        linha["servicos"][e["descricao"] or "Avulso"] += 1
    existente = None
    if tipo == "MENSAL":
        existente = Cobranca.objects.filter(cliente=cliente, competencia=comp, tipo="MENSAL").exclude(
            status=Cobranca.CANCELADA).first()
        if existente and existente.status == Cobranca.PAGA:
            linha["existentes"] += 1
            return
    # pagamento parcial: o recebido vira o honorário pago e o saldo fica em aberto como avulso
    devido = e["valor"] - e["desconto"] - e["retencao"]
    parcial = p["recebido_em"] and e["recebido"] - e["juros"] < devido - Decimal("0.01") and e["recebido"] > 0
    valor = e["valor"]
    if parcial:
        valor = e["recebido"] - e["juros"]
        obs += f" Pagamento parcial: valor do evento {e['valor']}."
    if existente:
        cob = existente
        cob.valor = valor
        cob.observacoes = (cob.observacoes + "\n" + obs).strip()
        cob.save()
        linha["baixados"] += 1
    else:
        cob = _nova(cliente, contrato if tipo == "MENSAL" else None, tipo, comp, descricao, valor, p["vencimento"],
                    usuario, obs)
        linha[{"MENSAL": "fixos", "13": "decimo", "AVULSO": "avulsos"}[tipo]] += 1
    if p["recebido_em"] and e["recebido"] > 0:
        cob.registrar_pagamento(p["recebido_em"], e["recebido"], "OUTRO", usuario)
        linha["recebido"] += e["recebido"]
    if parcial:
        saldo = devido - valor
        _nova(cliente, None, "AVULSO", comp, f"Saldo de {descricao}", saldo, p["vencimento"], usuario,
              f"Saldo do pagamento parcial ({marca}).")
        linha["parciais"] += 1
        linha["abertos"] += 1
        linha["em_aberto"] += saldo
