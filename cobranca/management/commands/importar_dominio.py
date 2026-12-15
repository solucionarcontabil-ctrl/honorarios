"""Importa os JSONL extraídos do backup do Domínio, etapa a etapa.

Uso:
    python manage.py importar_dominio --simular --etapa clientes
    python manage.py importar_dominio --etapa clientes
    python manage.py importar_dominio --etapa todas --dir /caminho/dos/jsonl

--simular é prévia exata (transação com rollback). O relatório traz só
contadores agregados por etapa, sem dado individual de cliente.
"""
import os
import re
from datetime import date

from django.core.management.base import BaseCommand, CommandError

from cobranca.importador_dominio import ETAPAS, executar

DIR_PADRAO = os.path.expanduser("~/workspace/backup-dominio/extracao/dados")


class Command(BaseCommand):
    help = "Importa clientes/honorários/cadastros dos JSONL do Domínio (idempotente)."

    def add_arguments(self, parser):
        parser.add_argument("--dir", default=DIR_PADRAO,
                            help=f"Pasta dos <tabela>.jsonl (padrão: {DIR_PADRAO}).")
        parser.add_argument("--etapa", default="todas",
                            choices=[*ETAPAS, "todas"],
                            help="Etapa a importar (padrão: todas, na ordem de carga).")
        parser.add_argument("--simular", action="store_true",
                            help="Prévia exata: roda tudo e desfaz (nada é gravado).")
        parser.add_argument("--preservar-contratos", action="store_true",
                            help="Mescla: não cria contratos/reajustes do Domínio; "
                                 "cobranças ligam no contrato ativo já existente.")
        parser.add_argument("--honorarios-ate", metavar="AAAA-MM",
                            help="Mescla: só importa cobranças de honorários com "
                                 "competência até este mês (inclusive).")

    def handle(self, *args, **opcoes):
        diretorio = os.path.expanduser(opcoes["dir"])
        if not os.path.isdir(diretorio):
            raise CommandError(f"Pasta de JSONL não encontrada: {diretorio}")
        ate = None
        if opcoes.get("honorarios_ate"):
            m = re.fullmatch(r"(\d{4})-(\d{2})", opcoes["honorarios_ate"])
            if not m or not 1 <= int(m.group(2)) <= 12:
                raise CommandError("--honorarios-ate deve ser AAAA-MM válido.")
            ate = date(int(m.group(1)), int(m.group(2)), 1)
        etapas = list(ETAPAS) if opcoes["etapa"] == "todas" else [opcoes["etapa"]]
        relatorios = executar(etapas, diretorio, simular=opcoes["simular"],
                              opcoes={"preservar_contratos": opcoes["preservar_contratos"],
                                      "honorarios_ate": ate})
        modo = "SIMULAÇÃO (nada gravado)" if opcoes["simular"] else "IMPORTAÇÃO"
        self.stdout.write(f"{modo} — pasta: {diretorio}")
        for nome in etapas:
            rel = relatorios[nome]
            self.stdout.write(f"\n[{nome}]")
            for chave, valor in sorted(rel.contadores.items()):
                self.stdout.write(f"  {chave}: {valor}")
            for motivo, valor in sorted(rel.erros.items()):
                self.stdout.write(self.style.WARNING(f"  ERRO {motivo}: {valor}"))
            if not rel.contadores and not rel.erros:
                self.stdout.write("  (sem registros)")
