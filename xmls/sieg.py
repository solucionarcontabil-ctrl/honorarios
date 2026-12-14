"""Download de XMLs do cofre da SIEG (API oficial v1, https://integracoes.sieg.com).

A chave fica só no servidor, no arquivo .env (SIEG_API_KEY=...), gerada no painel da SIEG em
Minha Conta → Integrações API SIEG. Nunca vai para o banco nem para a tela.

Fluxo: POST /api/v1/create-jwt (vale 24 h) → POST /api/v1/baixar-xmls em páginas de 50
(Take/Skip), com BaixarEventos para trazer cancelamentos. Limite da SIEG: 2 requisições por
minuto por chave; por isso há uma pausa entre as páginas e o trabalho roda no contêiner de
rotinas, nunca durante uma tela.
"""
import base64
import binascii
import io
import json
import logging
import os
import time
import zipfile
from datetime import date, timedelta

import requests
from django.utils import timezone

from . import services
from .models import Lote, SincronizacaoSieg

log = logging.getLogger(__name__)

URL = os.environ.get("SIEG_URL", "https://api.sieg.com").rstrip("/")
TAKE = 50
# tipos que o leitor do sistema entende (CF-e/SAT fica de fora)
TIPOS = [(1, "NF-e"), (4, "NFC-e"), (2, "CT-e"), (3, "NFS-e")]
INTERVALO = float(os.environ.get("SIEG_INTERVALO", "31"))  # segundos entre requisições (2/min)
MAX_PAGINAS = 4000  # trava de segurança por tipo e mês (200 mil notas)


class ErroSieg(Exception):
    pass


def chave():
    return os.environ.get("SIEG_API_KEY", "").strip()


def configurado():
    return bool(chave())


class Cliente:
    """Sessão com a SIEG: guarda o JWT e respeita o intervalo entre chamadas."""

    def __init__(self, pausa=INTERVALO, dormir=time.sleep):
        self.api_key = chave()
        if not self.api_key:
            raise ErroSieg("SIEG_API_KEY não configurada no servidor (.env).")
        self.pausa, self.dormir = pausa, dormir
        self.jwt, self.jwt_em, self.ultima = None, 0.0, 0.0
        self.requisicoes = 0

    def _esperar_vez(self):
        falta = self.pausa - (time.monotonic() - self.ultima)
        if self.ultima and falta > 0:
            self.dormir(falta)
        self.ultima = time.monotonic()

    def _post(self, caminho, corpo=None, headers=None, tentativas=5):
        for n in range(tentativas):
            self._esperar_vez()
            self.requisicoes += 1
            try:
                r = requests.post(URL + caminho, json=corpo, headers=headers, timeout=180)
            except requests.RequestException as e:
                if n == tentativas - 1:
                    raise ErroSieg(f"SIEG fora do ar ou sem rede ({e.__class__.__name__}).")
                self.dormir(30 * (n + 1))
                continue
            if r.status_code in (429, 500, 502, 503, 504, 408) and n < tentativas - 1:
                self.dormir(65 * (n + 1))  # passou do limite por minuto ou instabilidade
                continue
            return r
        return r

    def _token(self):
        if self.jwt and time.monotonic() - self.jwt_em < 20 * 3600:
            return self.jwt
        r = self._post("/api/v1/create-jwt", headers={
            "Accept": "application/json", "Content-Type": "application/json",
            "X-Access-Mode": "direct", "X-API-Key": self.api_key,
        })
        if r.status_code in (401, 403):
            raise ErroSieg("A SIEG recusou a chave (SIEG_API_KEY). Gere outra em Minha Conta → Integrações API SIEG.")
        if r.status_code >= 400:
            raise ErroSieg(f"SIEG não gerou o acesso (HTTP {r.status_code}): {_trecho(r)}")
        self.jwt, self.jwt_em = _ler_token(r), time.monotonic()
        if not self.jwt:
            raise ErroSieg("Resposta da SIEG sem token de acesso.")
        return self.jwt

    def baixar(self, tipo, inicio, fim, skip=0, por_upload=False):
        """Uma página (até 50 notas + eventos). Retorna os bytes do ZIP, ou None se não há nada."""
        campo = "DataUpload" if por_upload else "DataEmissao"
        corpo = {"TipoXml": tipo, "Take": TAKE, "Skip": skip, f"{campo}Inicio": f"{inicio:%Y-%m-%d}",
                 f"{campo}Fim": f"{fim:%Y-%m-%d}", "BaixarEventos": "true"}
        for tentativa in range(2):
            r = self._post("/api/v1/baixar-xmls", corpo, headers={
                "Accept": "application/json", "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token()}", "X-API-Key": self.api_key,
            })
            if r.status_code == 401 and tentativa == 0:
                self.jwt = None  # token venceu: pede outro e tenta de novo
                continue
            break
        if r.status_code == 404:
            return None  # "Nenhum arquivo XML localizado"
        if r.status_code in (401, 403):
            raise ErroSieg("A SIEG recusou o acesso ao cofre. Confira se a chave tem permissão de leitura.")
        if r.status_code >= 400:
            raise ErroSieg(f"SIEG respondeu HTTP {r.status_code}: {_trecho(r)}")
        return ler_resposta(r.content)


def _trecho(r):
    return (r.text or "")[:300].replace("\n", " ")


def _ler_token(r):
    try:
        dado = r.json()
    except ValueError:
        return r.text.strip().strip('"')
    if isinstance(dado, str):
        return dado
    if isinstance(dado, dict):
        for k in ("token", "Token", "jwt", "Jwt", "accessToken", "AccessToken", "access_token", "Data", "data"):
            if isinstance(dado.get(k), str):
                return dado[k]
    return ""


def _b64(texto):
    try:
        return base64.b64decode(texto, validate=False)
    except (binascii.Error, ValueError):
        return None


def ler_resposta(conteudo):
    """A SIEG devolve o ZIP em Base64 (a documentação) ou cru; aceita os dois e também lista de XMLs."""
    if not conteudo:
        return None
    if conteudo[:4] == b"PK\x03\x04":
        return conteudo
    texto = conteudo.decode("utf-8", "replace").strip()
    try:
        dado = json.loads(texto)
    except ValueError:
        dado = texto
    if isinstance(dado, dict):
        if dado.get("IsFailure") or dado.get("isFailure"):
            raise ErroSieg(str(dado.get("ErrorMessage") or dado.get("errorMessage") or "erro sem descrição")[:300])
        dado = next((dado[k] for k in ("Data", "data", "Xmls", "xmls", "Arquivo", "arquivo", "Zip", "zip")
                     if dado.get(k)), "")
    if isinstance(dado, list):  # lista de XMLs em Base64: vira um ZIP para o mesmo caminho de importação
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for i, item in enumerate(dado):
                bruto = _b64(item) if isinstance(item, str) else None
                if bruto:
                    z.writestr(f"sieg-{i}.xml", bruto)
        return buf.getvalue() if dado else None
    if isinstance(dado, str) and dado:
        bruto = _b64(dado)
        if bruto and bruto[:4] == b"PK\x03\x04":
            return bruto
        if bruto and bruto.lstrip()[:1] == b"<":
            return _zip_unico(bruto)
        if dado.lstrip().startswith("<"):
            return _zip_unico(dado.encode())
    raise ErroSieg("Resposta da SIEG em formato desconhecido.")


def _zip_unico(xml):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("sieg.xml", xml)
    return buf.getvalue()


def _qtd_xml(zip_bytes):
    try:
        return sum(1 for m in zipfile.ZipFile(io.BytesIO(zip_bytes)).infolist() if m.filename.lower().endswith(".xml"))
    except zipfile.BadZipFile:
        return 0


def _meses(inicio, fim):
    """Quebra o período em pedaços de no máximo um mês (a SIEG limita o intervalo)."""
    atual = inicio
    while atual <= fim:
        prox = (atual.replace(day=1) + timedelta(days=32)).replace(day=1)
        yield atual, min(fim, prox - timedelta(days=1))
        atual = prox


def executar(sinc, cliente=None):
    """Roda uma sincronização: baixa tudo do período e importa num único lote."""
    sinc.situacao, sinc.iniciada_em, sinc.mensagem = SincronizacaoSieg.RODANDO, timezone.now(), ""
    lote = sinc.lote or Lote.objects.create(origem="SIEG")
    sinc.lote = lote
    sinc.save()
    try:
        cliente = cliente or Cliente()
        for ini, fim in _meses(sinc.inicio, sinc.fim):
            for tipo, nome in TIPOS:
                skip = 0
                for _ in range(MAX_PAGINAS):
                    sinc.andamento = f"{nome} {ini:%m/%Y}, a partir da nota {skip + 1}"
                    sinc.requisicoes = cliente.requisicoes
                    sinc.save(update_fields=["andamento", "requisicoes"])
                    zip_bytes = cliente.baixar(tipo, ini, fim, skip, por_upload=sinc.por_upload)
                    if not zip_bytes:
                        break
                    qtd = _qtd_xml(zip_bytes)
                    services.importar([(f"sieg-{nome}-{ini:%Y-%m}-{skip}.zip", zip_bytes)], lote=lote)
                    if qtd < TAKE:  # última página (eventos vêm junto e podem passar de 50)
                        break
                    skip += TAKE
        sinc.situacao = SincronizacaoSieg.OK
        sinc.andamento = "Concluída"
    except ErroSieg as e:
        sinc.situacao, sinc.mensagem = SincronizacaoSieg.ERRO, str(e)
    except Exception as e:  # nunca deixa o pedido preso em "Baixando"
        log.exception("Erro na sincronização SIEG")
        sinc.situacao, sinc.mensagem = SincronizacaoSieg.ERRO, f"Erro inesperado: {e.__class__.__name__}: {e}"[:500]
    sinc.requisicoes = cliente.requisicoes if cliente else sinc.requisicoes
    sinc.terminada_em = timezone.now()
    sinc.save()
    if lote.novos:
        services.revincular()
    return sinc


def proxima_automatica(hoje=None):
    """Rotina diária: pega o que chegou na SIEG desde a última rodada (pela data de upload)."""
    hoje = hoje or timezone.localdate()
    ultima = (SincronizacaoSieg.objects.filter(automatica=True, situacao=SincronizacaoSieg.OK)
              .order_by("-fim").first())
    inicio = (ultima.fim - timedelta(days=1)) if ultima else hoje - timedelta(days=3)
    return SincronizacaoSieg.objects.create(automatica=True, por_upload=True, inicio=max(inicio, hoje - timedelta(days=31)),
                                            fim=hoje)


def ja_rodou_hoje(hoje=None):
    hoje = hoje or timezone.localdate()
    return SincronizacaoSieg.objects.filter(automatica=True, criada_em__date=hoje).exists()


def destravar():
    """Pedido que ficou em 'Baixando' porque o servidor reiniciou volta para a fila."""
    limite = timezone.now() - timedelta(hours=12)
    return SincronizacaoSieg.objects.filter(situacao=SincronizacaoSieg.RODANDO, iniciada_em__lt=limite).update(
        situacao=SincronizacaoSieg.PENDENTE, andamento="Retomada depois de interrupção")


def hoje_inicio_do_ano():
    hoje = timezone.localdate()
    return date(hoje.year, 1, 1), hoje
