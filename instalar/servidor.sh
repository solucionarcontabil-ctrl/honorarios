#!/usr/bin/env bash
# Instala ou atualiza o sistema num servidor Ubuntu (VPS). Rode dentro da pasta do sistema:
#   bash instalar/servidor.sh
# Na primeira vez pergunta o endereço (domínio) e gera sozinho as senhas internas.
# Nas próximas vezes só atualiza (baixa a versão nova e reinicia), sem mexer nos dados.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo ">> Instalando o Docker..."
  curl -fsSL https://get.docker.com | sh
fi

if [ ! -f .env ]; then
  echo
  read -rp "Endereço do sistema (ex.: sistema.seuescritorio.com.br ou o nome do servidor da Hostinger): " DOMINIO
  DOMINIO="$(echo "$DOMINIO" | tr -d '[:space:]' | sed -e 's#^https\?://##' -e 's#/.*##')"
  [ -n "$DOMINIO" ] || { echo "Endereço obrigatório."; exit 1; }
  SECRET=$(openssl rand -hex 40)
  DBPASS=$(openssl rand -hex 24)
  cp .env.example .env
  sed -i -e "s#^DOMINIO=.*#DOMINIO=${DOMINIO}#" -e "s#^ALLOWED_HOSTS=.*#ALLOWED_HOSTS=${DOMINIO}#" \
         -e "s#^SECRET_KEY=.*#SECRET_KEY=${SECRET}#" -e "s#^DB_PASSWORD=.*#DB_PASSWORD=${DBPASS}#" .env
  chmod 600 .env
  echo ">> Configuração criada (.env). As senhas internas foram geradas e ficam só neste servidor."
else
  echo ">> Configuração já existe: atualizando o sistema."
  git pull --ff-only
fi

if command -v ufw >/dev/null 2>&1; then
  ufw allow OpenSSH >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
  ufw --force enable >/dev/null
  echo ">> Firewall: liberadas só as portas 22 (acesso ao servidor), 80 e 443 (site)."
fi

mkdir -p backups
docker compose up -d --build
echo
echo ">> Pronto. Aguarde 1 minuto e acesse: https://$(grep '^DOMINIO=' .env | cut -d= -f2)"
echo ">> Para criar um usuário:  docker compose exec web python manage.py criar_usuario"
