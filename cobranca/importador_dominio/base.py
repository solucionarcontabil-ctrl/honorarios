"""Base do importador Domínio → sistema (JSONL extraído do backup).

Contrato de entrada: um arquivo ``<tabela>.jsonl`` por tabela do Domínio
(nome sem diferenciar maiúsculas), uma linha JSON por registro, chaves =
nomes das colunas originais (ex.: ``geempre.jsonl`` com ``codi_emp``,
``HRCONTRATO.jsonl`` com ``I_CONTRATO``). Valores: números podem vir como
número ou string; datas como ``AAAA-MM-DD`` (ou timestamp ISO).

Cada etapa é uma função ``importar(diretorio, rel)`` que só lê os arquivos
de que precisa e acumula contadores em ``rel`` (nunca dados individuais).
Para adicionar uma etapa nova (contábil, folha, fiscal...): criar um módulo
neste pacote com essa função e registrá-lo em ``ETAPAS`` no ``__init__`` —
o command ``importar_dominio`` passa a aceitá-la em ``--etapa`` sem outras
alterações. A ordem de ``ETAPAS`` é a ordem de execução de ``--etapa todas``.

Regras gerais (mesmas dos importadores Phoenix/histórico existentes):
- ``--simular`` roda tudo numa transação e desfaz no fim (prévia exata);
- idempotente por chave natural/``origem_ref``: reimportar cria 0;
- registro que já existe não é alterado (só completa campo vazio, em clientes);
- nada é inventado: documento/regime/valor ausente ou duvidoso vira contador
  no relatório, não um dado chutado.
"""
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction

CODIGO_ESCRITORIO = 199       # empresa do próprio escritório no Domínio
CODIGO_MODELO_MIN = 9000      # códigos >= 9000 são empresas-modelo/padrão


class Relatorio:
    """Contadores e erros agregados de uma etapa (sem dado individual)."""

    def __init__(self, etapa, opcoes=None):
        self.etapa = etapa
        self.opcoes = dict(opcoes or {})
        self.contadores = Counter()
        self.erros = Counter()

    def conta(self, chave, n=1):
        self.contadores[chave] += n

    def erro(self, motivo, n=1):
        self.erros[motivo] += n

    def como_dict(self):
        return {"contadores": dict(sorted(self.contadores.items())),
                "erros": dict(sorted(self.erros.items()))}


class _Simulacao(Exception):
    pass


def executar(etapas, diretorio, simular=False, opcoes=None):
    """Roda as etapas (lista de nomes) numa transação; simular desfaz tudo.

    Devolve {etapa: Relatorio}. Erro inesperado numa etapa desfaz a transação
    inteira (nada fica gravado pela metade) e propaga.
    """
    from . import ETAPAS

    relatorios = {}
    try:
        with transaction.atomic():
            for nome in etapas:
                rel = Relatorio(nome, opcoes=opcoes)
                ETAPAS[nome](diretorio, rel)
                relatorios[nome] = rel
            if simular:
                raise _Simulacao
    except _Simulacao:
        pass
    return relatorios


# ------------------------------------------------------------------ leitura

def _arquivo(diretorio, tabela):
    """Caminho do <tabela>.jsonl no diretório (sem diferenciar caixa) ou None."""
    if not diretorio or not os.path.isdir(diretorio):
        return None
    alvo = (tabela + ".jsonl").lower()
    for nome in os.listdir(diretorio):
        if nome.lower() == alvo:
            return os.path.join(diretorio, nome)
    return None


def ler_jsonl(diretorio, tabela):
    """Gerador de dicts do arquivo da tabela, ou None se o arquivo não existe.

    Linha inválida vira {"__erro_json__": True} para a etapa contar e seguir.
    """
    caminho = _arquivo(diretorio, tabela)
    if caminho is None:
        return None

    def _gerador():
        with open(caminho, encoding="utf-8") as fh:
            for linha in fh:
                linha = linha.strip()
                if not linha:
                    continue
                try:
                    yield json.loads(linha)
                except ValueError:
                    yield {"__erro_json__": True}

    return _gerador()


def carregar(diretorio, tabela, rel):
    """Lista completa da tabela (tabelas pequenas) ou None se ausente."""
    linhas = ler_jsonl(diretorio, tabela)
    if linhas is None:
        rel.conta(f"arquivo_ausente_{tabela.lower()}")
        return None
    saida = []
    for linha in linhas:
        if linha.get("__erro_json__"):
            rel.erro(f"json_invalido_{tabela.lower()}")
            continue
        saida.append(linha)
    return saida


# ------------------------------------------------------------------ valores

def texto(valor, limite=None):
    s = "" if valor is None else str(valor).strip()
    return s[:limite] if limite else s


def digitos(valor):
    return re.sub(r"\D", "", "" if valor is None else str(valor))


def inteiro(valor):
    try:
        return int(Decimal(str(valor)))
    except (InvalidOperation, ValueError, TypeError):
        return None


def decimal_(valor):
    if valor is None or valor == "":
        return None
    try:
        return Decimal(str(valor).replace(",", ".") if isinstance(valor, str) else str(valor))
    except InvalidOperation:
        return None


def data_iso(valor):
    """'AAAA-MM-DD' ou timestamp ISO -> date; qualquer outra coisa -> None."""
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    s = texto(valor)
    if len(s) < 10:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def email_valido(valor):
    s = texto(valor, 254)
    return s if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s) else ""


def normalizar_nome(valor):
    s = unicodedata.normalize("NFKD", texto(valor)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).upper().strip()


def empresa_importavel(codigo):
    """Código de empresa real do escritório (nem modelo, nem o escritório)."""
    return codigo is not None and codigo != CODIGO_ESCRITORIO and codigo < CODIGO_MODELO_MIN


def clientes_por_codigo():
    """{codigo_dominio: Cliente} dos clientes já cadastrados."""
    from cobranca.models import Cliente

    return {c.codigo: c for c in Cliente.objects.exclude(codigo__isnull=True)}
