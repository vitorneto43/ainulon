# Ainulon

**Busca inteligente. Privacidade por princípio.** Buscador próprio, com crawler, índice, ranking, respostas com IA e nenhum rastreamento.

- `crawler/`: rastreador em Python que respeita `robots.txt`, detecta idioma e data de publicação
- `api/`: API em FastAPI sobre PostgreSQL (busca, sugestões, respostas com IA)
- `web/`: interface em Next.js (ainulon.com)
- `infra/`: esquema do banco e sementes de URLs

## Subir

```bash
# crie um .env com POSTGRES_DB, POSTGRES_USER e POSTGRES_PASSWORD
docker compose up -d --build
```

Para atualizar um servidor que já está no ar:

```bash
git pull
docker compose up -d --build api crawler
```

Para pausar o crawler: `docker compose stop crawler`.

A API aplica sozinha as mudanças no banco ao iniciar (`api/schema.py`), sem apagar nada.

### Respostas com IA (opcional, local)

```bash
docker compose --profile ai up -d
docker exec ainulon-ollama ollama pull qwen2.5:7b-instruct
```

No `.env`:

```
AI_BASE_URL=http://ollama:11434/v1
AI_MODEL=qwen2.5:7b-instruct
```

Depois: `docker compose up -d api`. Qualquer servidor compatível com a API de chat da OpenAI funciona, mas só um modelo local mantém as perguntas dentro da sua infraestrutura.

## Ainulon para Sites (índice exclusivo)

Só sites com dono verificado são rastreados e indexados.

1. `POST /sites` com `{"domain": "seusite.com.br", "sitemap_url": "opcional"}` devolve um código.
2. O dono coloca `<meta name="ainulon-site-verification" content="CÓDIGO">` na página inicial, ou o arquivo `https://seusite.com.br/ainulon-verification.txt` com o código.
3. `POST /sites/verify` com `{"domain": "seusite.com.br"}` confere e libera o site.
4. O crawler lê o sitemap (informado, do robots.txt ou `/sitemap.xml`), indexa até 20000 páginas por site e revisita a cada 7 dias.

**Sites curados:** além dos verificados, o Ainulon rastreia uma lista própria de sites conhecidos (`api/curated_sites.txt`, um domínio por linha). A API sincroniza a lista ao iniciar; tirar uma linha tira o site do rastreio. Curados não ganham o selo ✓, que é só de quem verificou. Se o dono de um site curado verificar, ele passa a ser verificado.

`GET /sites/{dominio}` mostra o status. `POST /index` só aceita URLs de sites verificados. Interface: ainulon.com/sites.

Variáveis: `CRAWL_VERIFIED_ONLY=1` (crawler só em verificados), `SEARCH_VERIFIED_ONLY=0` (1 = a busca mostra só verificados e curados), `CURATED_SITES=1` (0 = ignora a lista de curados), `CRAWLER_MEM_LIMIT=768m`, `CRAWL_MAX_PAGES_PER_SITE=20000`, `CRAWL_MAX_DB_GB=20` (o crawler pausa quando o banco passa disso).

## Ainulon Anúncios (venda de espaço)

Anunciantes criam conta e anúncios em **ainulon.com/anunciar**. Cada anúncio tem título, endereço, texto e até 10 palavras-chave; quando a busca contém uma delas, até 2 anúncios aparecem no topo com o selo "Patrocinado". Cobrança mensal fixa no Stripe (`ADS_PRICE_CENTS`, padrão R$ 49,00 por anúncio; a quantidade da assinatura é o número de anúncios no ar).

No `.env` do servidor:

```
AUTH_SECRET=uma-frase-longa-e-secreta-com-mais-de-16-caracteres
STRIPE_SECRET_KEY=sk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
ADS_PRICE_CENTS=4900
```

Webhook no Stripe: `https://api.ainulon.com/billing/webhook`, eventos `checkout.session.completed`, `customer.subscription.updated` e `customer.subscription.deleted`.

Endpoints: `POST /auth/signup`, `POST /auth/login`, `GET /me`, `POST /ads`, `PUT /ads/{id}`, `DELETE /ads/{id}`, `GET /go/{id}` (conta o clique e redireciona), `POST /billing/checkout`, `POST /billing/portal`, `POST /billing/webhook`.

## Busca

`GET /search` ou `POST /search` (JSON, recomendado: a consulta não aparece em URLs).

| Parâmetro | Exemplo | O que faz |
| --- | --- | --- |
| `q` | `bolo de cenoura` | termos e operadores (obrigatório) |
| `page`, `limit` | `2`, `10` | paginação (até 50 por página) |
| `lang` | `pt,en` | idiomas |
| `site` | `gov.br,wikipedia.org` | só estes domínios (inclui subdomínios) |
| `exclude_site` | `pinterest.com` | remove domínios |
| `tld` | `br` | domínios de topo |
| `after`, `before` | `2025-01`, `2025-12-31` | período pela data de publicação (ou indexação) |
| `time` | `d`, `w`, `m`, `y` | últimas 24 h, semana, mês, ano |
| `sort` | `relevance`, `date` | ordenação |
| `per_domain` | `2` | máximo de resultados por domínio (`0` = livre) |
| `safe` | `true` | filtra conteúdo adulto |

### Operadores dentro de `q`

| Operador | Exemplo |
| --- | --- |
| frase exata | `"bolo de cenoura"` |
| excluir | `-chocolate`, `-"sem glúten"` |
| ou | `python OR java` |
| site / excluir site | `site:gov.br`, `-site:pinterest.com` |
| título | `intitle:receita` (`titulo:`) |
| endereço | `inurl:blog` (`url:`) |
| idioma | `lang:pt` (`idioma:`) |
| domínio de topo | `tld:br` |
| datas | `after:2025-01` (`depois:`), `before:2025` (`antes:`) |

Acentos são ignorados: `condominio` encontra `condomínio`.

### Ranking

Relevância textual (título > descrição > conteúdo) + termos no título + busca navegacional (`python` → python.org) + autoridade por links recebidos de outros domínios + atualidade + páginas iniciais, com limite de resultados por domínio para variar as fontes.

### Outros endpoints

- `GET /suggest?q=` sugestões a partir dos títulos do índice
- `POST /answer` resposta da IA com citações `[n]` para as fontes (aceita os mesmos filtros)
- `GET /capabilities` recursos ativos no servidor
- `POST /index` sugere uma URL para o crawler

## Privacidade

- Nenhuma consulta ou IP é gravado; o uvicorn roda com `--no-access-log`
- Nenhum cookie; cabeçalhos `no-store` e `no-referrer`
- Limite de requisições com hash do IP e chave aleatória só na memória, trocada a cada hora
- Links de resultado sem referer: o site não recebe sua busca
- Buscas compartilháveis ficam depois do `#`, que o navegador não envia ao servidor

## Testes

```bash
cd api && python -m unittest discover -s tests -v
```
