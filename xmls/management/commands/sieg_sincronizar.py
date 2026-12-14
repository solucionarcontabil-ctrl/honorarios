"""Baixa os XMLs do cofre da SIEG.

    python manage.py sieg_sincronizar --agendado         # o contêiner 'sieg' roda a cada 5 minutos
    python manage.py sieg_sincronizar --desde 2026-01-01 [--ate 2026-12-31]   # carga manual

--agendado: atende os pedidos feitos na tela (Notas fiscais → SIEG) e, uma vez por dia a partir
das 6h, baixa o que chegou na SIEG desde a última rodada. Sem SIEG_API_KEY não faz nada.
"""
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from xmls import sieg
from xmls.models import SincronizacaoSieg


def _data(texto):
    try:
        return date.fromisoformat(texto)
    except (TypeError, ValueError):
        raise CommandError(f"Data inválida: {texto!r} (use AAAA-MM-DD)")


class Command(BaseCommand):
    help = "Baixa XMLs do cofre da SIEG e importa no sistema."

    def add_arguments(self, parser):
        parser.add_argument("--agendado", action="store_true")
        parser.add_argument("--desde")
        parser.add_argument("--ate")
        parser.add_argument("--por-upload", action="store_true")

    def handle(self, *args, **o):
        if not sieg.configurado():
            if not o["agendado"]:
                raise CommandError("Configure SIEG_API_KEY no arquivo .env do servidor.")
            return
        if o["desde"]:
            sinc = SincronizacaoSieg.objects.create(inicio=_data(o["desde"]),
                                                    fim=_data(o["ate"]) if o["ate"] else timezone.localdate(),
                                                    por_upload=o["por_upload"])
            return self._rodar(sinc)
        if not o["agendado"]:
            raise CommandError("Use --agendado ou --desde AAAA-MM-DD.")
        sieg.destravar()
        pendente = SincronizacaoSieg.objects.filter(situacao=SincronizacaoSieg.PENDENTE).order_by("criada_em").first()
        if pendente:
            return self._rodar(pendente)
        if timezone.localtime().hour >= 6 and not sieg.ja_rodou_hoje():
            self._rodar(sieg.proxima_automatica())

    def _rodar(self, sinc):
        self.stdout.write(f"SIEG: {sinc.inicio:%d/%m/%Y} a {sinc.fim:%d/%m/%Y}…")
        sieg.executar(sinc)
        lt = sinc.lote
        resumo = (f"{lt.novos} nova(s), {lt.eventos} evento(s), {lt.repetidos} repetida(s), {lt.erros} erro(s)."
                  if lt else "")
        self.stdout.write(f"SIEG: {sinc.get_situacao_display()} — {resumo} {sinc.mensagem}")
