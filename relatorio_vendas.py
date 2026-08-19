#!/usr/bin/env python3
"""Relatório semanal de vendas — extração via API Omie.

Roda na máquina que tem acesso à API da Omie. As credenciais vêm sempre do
ambiente (OMIE_APP_KEY / OMIE_APP_SECRET) ou de um arquivo .env local, nunca
do código — este repositório é público.

Uso típico:
    python3 relatorio_vendas.py                    # semana passada (seg-dom)
    python3 relatorio_vendas.py --de 01/08/2026 --ate 07/08/2026
    python3 relatorio_vendas.py --raw              # inspeciona o JSON cru
    python3 relatorio_vendas.py --sample           # roda offline, sem API
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

URL_PEDIDOS = "https://app.omie.com.br/api/v1/produtos/pedido/"
URL_CLIENTES = "https://app.omie.com.br/api/v1/geral/clientes/"

REGISTROS_POR_PAGINA = 500
TIMEOUT = 60

# A Omie sinaliza "consulta sem resultados" como erro; não é falha de verdade.
FAULTS_VAZIO = ("nao existem registros", "não existem registros")


class OmieError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# credenciais
# --------------------------------------------------------------------------

def carrega_dotenv(caminho: Path) -> None:
    """Carrega um .env simples (CHAVE=valor) sem sobrescrever o ambiente."""
    if not caminho.is_file():
        return
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, _, valor = linha.partition("=")
        os.environ.setdefault(chave.strip(), valor.strip().strip("'\""))


def credenciais() -> tuple[str, str]:
    carrega_dotenv(Path(__file__).resolve().parent / ".env")
    app_key = os.environ.get("OMIE_APP_KEY", "").strip()
    app_secret = os.environ.get("OMIE_APP_SECRET", "").strip()
    if not app_key or not app_secret:
        sys.exit(
            "ERRO: defina OMIE_APP_KEY e OMIE_APP_SECRET no ambiente ou em um\n"
            "arquivo .env ao lado deste script (veja .env.example).\n"
            "Nunca comite essas credenciais — o repositório é público."
        )
    return app_key, app_secret


# --------------------------------------------------------------------------
# acesso à API
# --------------------------------------------------------------------------

def chama_omie(url: str, call: str, param: dict, app_key: str, app_secret: str) -> dict:
    corpo = json.dumps(
        {"call": call, "app_key": app_key, "app_secret": app_secret, "param": [param]}
    ).encode("utf-8")
    req = urllib.request.Request(
        url, data=corpo, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        bruto = exc.read().decode("utf-8", errors="replace")
        try:
            erro = json.loads(bruto)
        except json.JSONDecodeError:
            raise OmieError(f"HTTP {exc.code} em {call}: {bruto[:400]}") from exc
        fault = str(erro.get("faultstring", "")).lower()
        if any(marca in fault for marca in FAULTS_VAZIO):
            return {}
        raise OmieError(f"{call}: {erro.get('faultstring', bruto[:400])}") from exc


def lista_pedidos(de: str, ate: str, app_key: str, app_secret: str) -> list[dict]:
    """Baixa todos os pedidos do período, paginando até o fim."""
    pedidos: list[dict] = []
    pagina = 1
    while True:
        param = {
            "pagina": pagina,
            "registros_por_pagina": REGISTROS_POR_PAGINA,
            "apenas_importado_api": "N",
            "filtrar_por_data_de": de,
            "filtrar_por_data_ate": ate,
        }
        dados = chama_omie(URL_PEDIDOS, "ListarPedidos", param, app_key, app_secret)
        lote = dados.get("pedido_venda_produto") or []
        pedidos.extend(lote)
        total_paginas = int(dados.get("total_de_paginas") or 1)
        print(f"  página {pagina}/{total_paginas} — {len(lote)} pedidos", file=sys.stderr)
        if not lote or pagina >= total_paginas:
            break
        pagina += 1
    return pedidos


def mapa_clientes(app_key: str, app_secret: str) -> dict[int, str]:
    """codigo_cliente -> razão social. ListarPedidos só devolve o código."""
    nomes: dict[int, str] = {}
    pagina = 1
    while True:
        param = {
            "pagina": pagina,
            "registros_por_pagina": REGISTROS_POR_PAGINA,
            "apenas_importado_api": "N",
        }
        dados = chama_omie(
            URL_CLIENTES, "ListarClientesResumido", param, app_key, app_secret
        )
        lote = dados.get("clientes_cadastro_resumido") or []
        for cli in lote:
            codigo = cli.get("codigo_cliente")
            if codigo is not None:
                nomes[int(codigo)] = (
                    cli.get("razao_social") or cli.get("nome_fantasia") or ""
                ).strip()
        total_paginas = int(dados.get("total_de_paginas") or 1)
        if not lote or pagina >= total_paginas:
            break
        pagina += 1
    return nomes


# --------------------------------------------------------------------------
# normalização
# --------------------------------------------------------------------------
# ATENÇÃO: os nomes de campo abaixo seguem o layout documentado do
# ListarPedidos. Rode com --raw uma vez e confira contra a sua conta antes de
# confiar nos números; se algo divergir, ajuste apenas estas funções.

def _primeiro(dic: dict, *chaves, padrao=None):
    for chave in chaves:
        if chave in dic and dic[chave] not in (None, ""):
            return dic[chave]
    return padrao


def _num(valor) -> float:
    if valor in (None, ""):
        return 0.0
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip().replace(".", "").replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return 0.0


def normaliza_pedido(bruto: dict, nomes: dict[int, str]) -> dict:
    cab = bruto.get("cabecalho") or {}
    total = bruto.get("total_pedido") or {}
    info = bruto.get("infoCadastro") or {}

    codigo_cliente = _primeiro(cab, "codigo_cliente", padrao=0)
    try:
        codigo_cliente = int(codigo_cliente)
    except (TypeError, ValueError):
        codigo_cliente = 0

    itens = []
    for det in bruto.get("det") or []:
        prod = det.get("produto") or {}
        quantidade = _num(_primeiro(prod, "quantidade"))
        unitario = _num(_primeiro(prod, "valor_unitario"))
        valor_total = _num(_primeiro(prod, "valor_total", "valor_mercadoria"))
        itens.append(
            {
                "codigo": _primeiro(prod, "codigo_produto", "codigo", padrao=""),
                "descricao": (_primeiro(prod, "descricao", padrao="") or "").strip(),
                "quantidade": quantidade,
                "valor_total": valor_total or quantidade * unitario,
            }
        )

    valor_pedido = _num(
        _primeiro(total, "valor_total_pedido", "valor_mercadorias")
    ) or sum(item["valor_total"] for item in itens)

    return {
        "numero": _primeiro(cab, "numero_pedido", "codigo_pedido", padrao=""),
        "data": _primeiro(cab, "data_previsao", padrao="")
        or _primeiro(info, "dInc", padrao=""),
        "codigo_cliente": codigo_cliente,
        "cliente": nomes.get(codigo_cliente, f"cliente {codigo_cliente}"),
        "etapa": str(_primeiro(cab, "etapa", padrao="") or "").strip(),
        "valor": valor_pedido,
        "itens": itens,
    }


# --------------------------------------------------------------------------
# agregação
# --------------------------------------------------------------------------

def agrega(pedidos: list[dict]) -> dict:
    faturamento = sum(p["valor"] for p in pedidos)
    qtd = len(pedidos)

    por_cliente: dict[str, float] = defaultdict(float)
    por_etapa: dict[str, list] = defaultdict(lambda: [0, 0.0])
    por_produto: dict[str, list] = defaultdict(lambda: [0.0, 0.0])

    for p in pedidos:
        por_cliente[p["cliente"]] += p["valor"]
        etapa = p["etapa"] or "(sem etapa)"
        por_etapa[etapa][0] += 1
        por_etapa[etapa][1] += p["valor"]
        for item in p["itens"]:
            chave = item["descricao"] or str(item["codigo"])
            por_produto[chave][0] += item["quantidade"]
            por_produto[chave][1] += item["valor_total"]

    return {
        "qtd_pedidos": qtd,
        "faturamento": faturamento,
        "ticket_medio": faturamento / qtd if qtd else 0.0,
        "clientes": sorted(por_cliente.items(), key=lambda kv: kv[1], reverse=True),
        "produtos": sorted(por_produto.items(), key=lambda kv: kv[1][1], reverse=True),
        "etapas": sorted(por_etapa.items(), key=lambda kv: kv[1][1], reverse=True),
    }


def brl(valor: float) -> str:
    texto = f"{valor:,.2f}".replace(",", "\x00").replace(".", ",").replace("\x00", ".")
    return f"R$ {texto}"


def monta_markdown(res: dict, de: str, ate: str, top: int) -> str:
    linhas = [
        f"# Relatório semanal de vendas",
        "",
        f"Período: **{de} a {ate}**  ",
        f"Gerado em: {datetime.now().strftime('%d/%m/%Y %H:%M')}",
        "",
        "## Indicadores",
        "",
        "| Indicador | Valor |",
        "| --- | ---: |",
        f"| Pedidos no período | {res['qtd_pedidos']} |",
        f"| Faturamento total | {brl(res['faturamento'])} |",
        f"| Ticket médio | {brl(res['ticket_medio'])} |",
        "",
    ]

    if res["qtd_pedidos"] == 0:
        linhas += ["Nenhum pedido encontrado no período.", ""]
        return "\n".join(linhas)

    linhas += [f"## Top {top} clientes", "", "| Cliente | Valor | % |", "| --- | ---: | ---: |"]
    for nome, valor in res["clientes"][:top]:
        parte = valor / res["faturamento"] * 100 if res["faturamento"] else 0
        linhas.append(f"| {nome} | {brl(valor)} | {parte:.1f}% |")

    linhas += ["", f"## Top {top} produtos", "", "| Produto | Qtde | Valor |", "| --- | ---: | ---: |"]
    for nome, (quantidade, valor) in res["produtos"][:top]:
        linhas.append(f"| {nome} | {quantidade:g} | {brl(valor)} |")

    linhas += ["", "## Pedidos por etapa", "", "| Etapa | Pedidos | Valor |", "| --- | ---: | ---: |"]
    for etapa, (quantidade, valor) in res["etapas"]:
        linhas.append(f"| {etapa} | {quantidade} | {brl(valor)} |")

    linhas.append("")
    return "\n".join(linhas)


def escreve_csv(pedidos: list[dict], destino: Path) -> None:
    with destino.open("w", newline="", encoding="utf-8-sig") as fh:
        escritor = csv.writer(fh, delimiter=";")
        escritor.writerow(["numero", "data", "cliente", "etapa", "valor", "itens"])
        for p in pedidos:
            escritor.writerow(
                [p["numero"], p["data"], p["cliente"], p["etapa"],
                 f"{p['valor']:.2f}".replace(".", ","), len(p["itens"])]
            )


# --------------------------------------------------------------------------
# período e amostra offline
# --------------------------------------------------------------------------

def semana_passada(hoje: date | None = None) -> tuple[str, str]:
    """Segunda a domingo da semana anterior à de referência."""
    hoje = hoje or date.today()
    segunda_desta = hoje - timedelta(days=hoje.weekday())
    segunda = segunda_desta - timedelta(days=7)
    domingo = segunda + timedelta(days=6)
    return segunda.strftime("%d/%m/%Y"), domingo.strftime("%d/%m/%Y")


# Dados FICTÍCIOS, só para validar o formato de saída sem tocar na API.
AMOSTRA = [
    {
        "cabecalho": {"numero_pedido": "1001", "codigo_cliente": 1,
                      "data_previsao": "03/08/2026", "etapa": "50"},
        "det": [{"produto": {"codigo_produto": "A1", "descricao": "PRODUTO EXEMPLO A",
                             "quantidade": 10, "valor_unitario": 150.0,
                             "valor_total": 1500.0}}],
        "total_pedido": {"valor_total_pedido": 1500.0},
    },
    {
        "cabecalho": {"numero_pedido": "1002", "codigo_cliente": 2,
                      "data_previsao": "05/08/2026", "etapa": "20"},
        "det": [{"produto": {"codigo_produto": "B2", "descricao": "PRODUTO EXEMPLO B",
                             "quantidade": 4, "valor_unitario": 800.0,
                             "valor_total": 3200.0}}],
        "total_pedido": {"valor_total_pedido": 3200.0},
    },
]


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    de_padrao, ate_padrao = semana_passada()
    parser = argparse.ArgumentParser(
        description="Gera o relatório semanal de vendas a partir da API da Omie."
    )
    parser.add_argument("--de", default=de_padrao, help=f"data inicial DD/MM/AAAA (padrão: {de_padrao})")
    parser.add_argument("--ate", default=ate_padrao, help=f"data final DD/MM/AAAA (padrão: {ate_padrao})")
    parser.add_argument("--top", type=int, default=10, help="itens nos rankings (padrão: 10)")
    parser.add_argument("--out", default=".", help="diretório de saída (padrão: atual)")
    parser.add_argument("--sem-clientes", action="store_true",
                        help="não buscar razão social (menos chamadas à API)")
    parser.add_argument("--raw", action="store_true",
                        help="imprime o JSON cru da primeira página e sai")
    parser.add_argument("--sample", action="store_true",
                        help="usa dados fictícios embutidos, sem rede")
    args = parser.parse_args(argv)

    for rotulo, valor in (("--de", args.de), ("--ate", args.ate)):
        try:
            datetime.strptime(valor, "%d/%m/%Y")
        except ValueError:
            sys.exit(f"ERRO: {rotulo}='{valor}' não está no formato DD/MM/AAAA.")

    if args.sample:
        print("AVISO: --sample usa dados FICTÍCIOS, não são suas vendas.", file=sys.stderr)
        pedidos = [normaliza_pedido(p, {1: "CLIENTE EXEMPLO UM", 2: "CLIENTE EXEMPLO DOIS"})
                   for p in AMOSTRA]
    else:
        app_key, app_secret = credenciais()

        if args.raw:
            dados = chama_omie(
                URL_PEDIDOS, "ListarPedidos",
                {"pagina": 1, "registros_por_pagina": 3, "apenas_importado_api": "N",
                 "filtrar_por_data_de": args.de, "filtrar_por_data_ate": args.ate},
                app_key, app_secret,
            )
            print(json.dumps(dados, indent=2, ensure_ascii=False))
            return 0

        print(f"Consultando pedidos de {args.de} a {args.ate}...", file=sys.stderr)
        try:
            brutos = lista_pedidos(args.de, args.ate, app_key, app_secret)
            nomes = {} if args.sem_clientes else mapa_clientes(app_key, app_secret)
        except OmieError as exc:
            sys.exit(f"ERRO na API da Omie: {exc}")
        pedidos = [normaliza_pedido(p, nomes) for p in brutos]

    resultado = agrega(pedidos)

    destino = Path(args.out)
    destino.mkdir(parents=True, exist_ok=True)
    sufixo = f"{args.de.replace('/', '-')}_a_{args.ate.replace('/', '-')}"
    caminho_md = destino / f"relatorio_vendas_{sufixo}.md"
    caminho_csv = destino / f"pedidos_{sufixo}.csv"

    caminho_md.write_text(monta_markdown(resultado, args.de, args.ate, args.top), encoding="utf-8")
    escreve_csv(pedidos, caminho_csv)

    print(f"\n{resultado['qtd_pedidos']} pedidos — {brl(resultado['faturamento'])}", file=sys.stderr)
    print(f"Gerado: {caminho_md}", file=sys.stderr)
    print(f"Gerado: {caminho_csv}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
