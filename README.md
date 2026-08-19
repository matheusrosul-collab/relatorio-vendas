# Relatório semanal de vendas — Omie

Script de extração de pedidos de venda da API da Omie e geração do relatório
semanal em Markdown + CSV.

## Por que rodar na sua máquina

A API da Omie (`app.omie.com.br`) não é alcançável a partir do ambiente remoto
do Claude Code — a política de egresso responde `403` no CONNECT. Por isso o
fluxo é misto: o script é versionado aqui, mas a execução e o acesso à API
acontecem na máquina que já tem as credenciais.

## Instalação

Nenhuma dependência externa — só Python 3.9+ (usa apenas a biblioteca padrão).

```bash
git clone https://github.com/matheusrosul-collab/relatorio-vendas.git
cd relatorio-vendas
cp .env.example .env    # preencha com app_key e app_secret
```

> O `.env` está no `.gitignore`. **Este repositório é público** — credencial
> nunca pode ser commitada aqui.

## Uso

```bash
python3 relatorio_vendas.py                          # semana passada (seg–dom)
python3 relatorio_vendas.py --de 01/08/2026 --ate 07/08/2026
python3 relatorio_vendas.py --top 20                 # rankings maiores
python3 relatorio_vendas.py --sem-clientes           # pula busca de razão social
python3 relatorio_vendas.py --out relatorios/        # diretório de saída
```

Gera dois arquivos:

- `relatorio_vendas_<periodo>.md` — indicadores, top clientes, top produtos,
  quebra por etapa;
- `pedidos_<periodo>.csv` — um registro por pedido (`;` como separador, BOM
  UTF-8, para abrir direto no Excel).

## Antes de confiar nos números: valide o layout

O mapeamento de campos segue o layout documentado do `ListarPedidos`, mas **não
foi testado contra a sua conta** — a API não é acessível do ambiente onde o
script foi escrito. Rode uma vez:

```bash
python3 relatorio_vendas.py --raw --de 01/08/2026 --ate 07/08/2026
```

Isso imprime o JSON cru de até 3 pedidos. Confira se `total_pedido.valor_total_pedido`,
`cabecalho.etapa` e `det[].produto.*` batem com o que aparece. Se divergirem,
ajuste apenas `normaliza_pedido()` — o resto do script não depende do layout.

Dois pontos que costumam variar por conta:

- **Período**: o filtro usa `filtrar_por_data_de`/`filtrar_por_data_ate`, que na
  Omie corresponde à data de *previsão* do pedido. Se o seu relatório fecha por
  data de emissão ou de faturamento, troque o filtro.
- **Etapa**: vem como código (`20`, `50`, …). Se quiser os rótulos, dá para
  mapear via `ListarEtapasPedido`.

## Modo offline

```bash
python3 relatorio_vendas.py --sample
```

Roda a agregação e a formatação com dados **fictícios** embutidos, sem tocar na
rede. Serve para conferir o formato de saída — os números não são vendas reais.
