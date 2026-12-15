"""Importador do backup do Domínio (JSONL) — etapas registráveis.

Ordem de carga de ``--etapa todas``: clientes -> honorarios -> cadastros ->
contabil -> fiscal -> folha. Cada etapa é ``importar(diretorio, rel)``
(ver base.py); o command lê as escolhas daqui.
"""
from . import cadastros, clientes, contabil, fiscal, folha, honorarios
from .base import Relatorio, executar  # noqa: F401

ETAPAS = {
    "clientes": clientes.importar,
    "honorarios": honorarios.importar,
    "cadastros": cadastros.importar,
    "contabil": contabil.importar,
    "fiscal": fiscal.importar,
    "folha": folha.importar,
}
