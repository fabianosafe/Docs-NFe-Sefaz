#!/usr/bin/env python3
"""
Scraper para download de documentos NF-e do portal da Fazenda.
Seções suportadas: manuais, esquemas-xml, notas-tecnicas, informes-tecnicos, diversos

Prefixos de arquivo:
  Manuais:         YYYY-MM-DD-[nome]
  Esquemas XML:    em-uso-YYYY-MM-DD-[nome]  | homologacao-YYYY-MM-DD-[nome] | deuso-YYYY-MM-DD-[nome]
  Notas Técnicas:  vigente-YYYY-MM-DD-[nome] | nao-vigente-YYYY-MM-DD-[nome]
  Informes Téc.:   vigente-YYYY-MM-DD-[nome] | nao-vigente-YYYY-MM-DD-[nome]
  Diversos:        vigente-YYYY-MM-DD-[nome] | expirado-YYYY-MM-DD-[nome]

Uso:
  python baixar_documentos_nfe.py                        # todas as seções
  python baixar_documentos_nfe.py --secao manuais        # só manuais
  python baixar_documentos_nfe.py --secao esquemas-xml notas-tecnicas
  python baixar_documentos_nfe.py --forcar               # rebaixa arquivos existentes
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Configuração das seções
# ---------------------------------------------------------------------------

BASE_URL = "https://www.nfe.fazenda.gov.br/portal/"
RAIZ = Path(__file__).parent / "sefaz-documentos" / "downloads"

# Para cada tituloSessao encontrado na página → qual prefixo de status usar
STATUS_MAP = {
    # Esquemas XML
    "VERSÕES OFICIAIS (em uso)":          "em-uso",
    "VERSÕES PARA TESTES (Homologação)":  "homologacao",
    "VERSÕES ANTERIORES (em desuso)":     "deuso",
    # Notas Técnicas e Informes
    "Documentos vigentes":                "vigente",
    "Documentos não vigentes":            "nao-vigente",
    # Diversos
    "Vigentes":                           "vigente",
    "Vigência expirada":                  "expirado",
}

SECOES = {
    "manuais": {
        "url":            BASE_URL + "listaConteudo.aspx?tipoConteudo=ndIjl+iEFdE=",
        "dir":            RAIZ / "manuais",
        "default_status": None,  # sem prefixo de status, só data
    },
    "esquemas-xml": {
        "url":            BASE_URL + "listaConteudo.aspx?tipoConteudo=BMPFMBoln3w=",
        "dir":            RAIZ / "esquemas-xml",
        "default_status": "deuso",
    },
    "notas-tecnicas": {
        "url":            BASE_URL + "listaConteudo.aspx?tipoConteudo=04BIflQt1aY=",
        "dir":            RAIZ / "notas-tecnicas",
        "default_status": "nao-vigente",
    },
    "informes-tecnicos": {
        "url":            BASE_URL + "listaConteudo.aspx?tipoConteudo=hXzemuyNHW4=",
        "dir":            RAIZ / "informes-tecnicos",
        "default_status": "nao-vigente",
    },
    "diversos": {
        "url":            BASE_URL + "listaConteudo.aspx?tipoConteudo=/NJarYc9nus=",
        "dir":            RAIZ / "diversos",
        "default_status": "expirado",
    },
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_RE_DATA = re.compile(r'(\d{2})[/\-](\d{2})[/\-](\d{2,4})')
_RE_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RE_PREFIXO = re.compile(
    r'^(?:em-uso|homologacao|deuso|vigente|nao-vigente|expirado)-(?:\d{4}-\d{2}-\d{2}-)?'
)


def extrair_data(texto: str) -> str | None:
    """Extrai a primeira data DD/MM/YYYY e retorna YYYY-MM-DD."""
    m = _RE_DATA.search(texto)
    if not m:
        return None
    d, mes, a = m.group(1), m.group(2), m.group(3)
    if len(a) == 2:
        a = "20" + a
    return f"{a}-{mes}-{d}"


def sanitize(name: str) -> str:
    """Remove caracteres inválidos para nomes de arquivo."""
    name = _RE_INVALID.sub('_', name)
    name = re.sub(r'_+', '_', name).strip(". _")
    return name[:180]


def conteudo_id(url: str) -> str | None:
    """Extrai o valor do parâmetro 'conteudo' — ID estável do documento."""
    qs = parse_qs(urlparse(url).query)
    vals = qs.get("conteudo", [])
    return vals[0].strip() if vals else None


def montar_prefixo(status: str | None, data: str | None) -> str:
    """Monta prefixo: [status-]YYYY-MM-DD- ou vazio."""
    partes = []
    if status:
        partes.append(status)
    if data:
        partes.append(data)
    return ("-".join(partes) + "-") if partes else ""


def nome_via_cd(resp: requests.Response, fallback: str, ext: str) -> str:
    """Extrai nome do Content-Disposition; usa fallback se falhar."""
    cd = resp.headers.get("Content-Disposition", "")
    m = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', cd, re.IGNORECASE)
    if m:
        raw = m.group(1).strip()
        try:
            name = raw.encode("latin-1").decode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            name = raw
        name = sanitize(name)
        if not name.lower().endswith(ext):
            name += ext
        return name
    return sanitize(fallback) + ext

# ---------------------------------------------------------------------------
# Coleta de itens da página
# ---------------------------------------------------------------------------

def coletar_itens(session: requests.Session, cfg: dict, secao_nome: str) -> list[dict]:
    """
    Percorre a página respeitando os separadores tituloSessao.
    Retorna lista de dicts: nome, url, status, data, doc_id
    """
    print(f"  🔍 Acessando {cfg['url']}")
    resp = session.get(cfg["url"], timeout=30)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "lxml")

    # Localiza container principal
    container = soup.find("div", class_="indentacaoConteudo")
    if not container:
        for div in soup.find_all("div"):
            if div.find("a", href=lambda h: h and "exibirArquivo" in h):
                container = div
                break

    if not container:
        print(f"  ⚠️  Container não encontrado em {secao_nome}")
        return []

    itens = []
    status_atual = cfg["default_status"]

    for child in container.descendants:
        if not hasattr(child, "name"):
            continue

        # Atualiza status ao encontrar tituloSessao
        if child.name == "p" and "tituloSessao" in (child.get("class") or []):
            txt_sessao = child.get_text(strip=True).replace("\xa0", " ").strip()
            for chave, valor in STATUS_MAP.items():
                if chave.lower() in txt_sessao.lower():
                    status_atual = valor
                    break
            continue

        # Processa links de arquivo
        if child.name == "a" and child.get("href"):
            href = child["href"].strip()
            if "exibirArquivo" not in href:
                continue

            texto = child.get_text(separator=" ", strip=True).replace("\xa0", " ").strip()
            if not texto or "ver histórico" in texto.lower():
                continue

            texto_limpo = re.sub(r'^[-\s>]+', '', texto).strip()
            url_completa = urljoin(BASE_URL, href)
            doc_id = conteudo_id(url_completa)
            data = extrair_data(texto)

            itens.append({
                "nome":   texto_limpo,
                "url":    url_completa,
                "status": status_atual,
                "data":   data,
                "doc_id": doc_id,
            })

    return itens

# ---------------------------------------------------------------------------
# Manifesto (rastreia arquivos e status para detectar renomeações)
# ---------------------------------------------------------------------------

def carregar_manifesto(diretorio: Path) -> dict:
    arq = diretorio / ".manifesto.json"
    if arq.exists():
        try:
            return json.loads(arq.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def salvar_manifesto(diretorio: Path, manifesto: dict) -> None:
    arq = diretorio / ".manifesto.json"
    arq.write_text(json.dumps(manifesto, ensure_ascii=False, indent=2), encoding="utf-8")

# ---------------------------------------------------------------------------
# Download e renomeação
# ---------------------------------------------------------------------------

def detectar_extensao(resp: requests.Response, url: str) -> tuple[str, bool]:
    ct = resp.headers.get("Content-Type", "").lower()
    if "pdf" in ct:
        return ".pdf", True
    if "zip" in ct or "octet-stream" in ct:
        return ".zip", True
    if url.lower().endswith(".pdf"):
        return ".pdf", True
    if url.lower().endswith(".zip"):
        return ".zip", True
    return "", False


def processar_item(
    session: requests.Session,
    item: dict,
    diretorio: Path,
    manifesto: dict,
    forcar: bool,
) -> str:
    """
    Baixa, verifica ou renomeia um arquivo.
    Retorna: 'baixado', 'renomeado', 'pulado', 'erro'
    """
    doc_id = item["doc_id"]
    novo_status = item["status"]
    novo_prefixo = montar_prefixo(novo_status, item["data"])

    entrada = manifesto.get(doc_id) if doc_id else None

    # --- Verifica se precisa renomear (mudança de status) ---
    if entrada and not forcar:
        arquivo_atual = diretorio / entrada["arquivo"]

        if arquivo_atual.exists():
            status_ant = entrada.get("status")
            if novo_status != status_ant:
                # Remove prefixo antigo para recompor com o novo
                nome_base = _RE_PREFIXO.sub('', entrada["arquivo"])
                # Remove também prefixo de data sem status (caso status anterior era None)
                nome_base = re.sub(r'^\d{4}-\d{2}-\d{2}-', '', nome_base)
                novo_nome = novo_prefixo + nome_base
                novo_arquivo = diretorio / novo_nome
                if arquivo_atual != novo_arquivo:
                    arquivo_atual.rename(novo_arquivo)
                    print(f"  🔄 Renomeado: {entrada['arquivo']}")
                    print(f"          → {novo_nome}")
                    manifesto[doc_id] = {
                        "arquivo": novo_nome,
                        "status":  novo_status,
                        "nome":    item["nome"],
                    }
                    return "renomeado"
            # Arquivo existe e status não mudou
            print(f"  ⏭️  Já existe: {entrada['arquivo']}")
            return "pulado"
        # Arquivo no manifesto mas não no disco — rebaixa
        del manifesto[doc_id]

    # --- Download ---
    print(f"  ⬇️  Baixando: {item['nome'][:70]}")
    try:
        resp = session.get(item["url"], timeout=60, stream=True)
        resp.raise_for_status()
    except Exception as e:
        print(f"  ❌ Erro na requisição: {e}")
        return "erro"

    ext, suportado = detectar_extensao(resp, item["url"])
    if not suportado:
        ct = resp.headers.get("Content-Type", "desconhecido")
        print(f"  ⚠️  Tipo não suportado ({ct}), pulando.")
        return "erro"

    nome_base = nome_via_cd(resp, item["nome"], ext)
    nome_final = novo_prefixo + nome_base
    destino = diretorio / nome_final

    if destino.exists() and forcar:
        destino.unlink()

    try:
        with open(destino, "wb") as f:
            for chunk in resp.iter_content(chunk_size=16384):
                f.write(chunk)
    except Exception as e:
        print(f"  ❌ Erro ao salvar: {e}")
        if destino.exists():
            destino.unlink()
        return "erro"

    kb = destino.stat().st_size / 1024
    print(f"  ✅ Salvo ({kb:.0f} KB): {nome_final}")

    if doc_id:
        manifesto[doc_id] = {
            "arquivo": nome_final,
            "status":  novo_status,
            "nome":    item["nome"],
        }

    return "baixado"

# ---------------------------------------------------------------------------
# Processamento de uma seção
# ---------------------------------------------------------------------------

def processar_secao(session: requests.Session, nome: str, cfg: dict, forcar: bool) -> dict:
    print(f"\n{'='*60}")
    print(f"📂 Seção: {nome.upper()}")
    print(f"{'='*60}")

    diretorio: Path = cfg["dir"]
    diretorio.mkdir(parents=True, exist_ok=True)

    manifesto = carregar_manifesto(diretorio)
    itens = coletar_itens(session, cfg, nome)

    if not itens:
        print(f"  ⚠️  Nenhum item encontrado.")
        return {"baixado": 0, "renomeado": 0, "pulado": 0, "erro": 0}

    status_count: dict = {}
    for item in itens:
        k = item["status"] or "sem-status"
        status_count[k] = status_count.get(k, 0) + 1
    print(f"  📋 {len(itens)} itens: " +
          ", ".join(f"{s}={n}" for s, n in status_count.items()))

    contadores: dict[str, int] = {"baixado": 0, "renomeado": 0, "pulado": 0, "erro": 0}

    for i, item in enumerate(itens, 1):
        status_label = item["status"] or "—"
        data_label = item["data"] or "sem-data"
        print(f"\n  [{i}/{len(itens)}] [{status_label}] [{data_label}]")
        print(f"  {item['nome'][:80]}")

        resultado = processar_item(session, item, diretorio, manifesto, forcar)
        contadores[resultado] += 1
        salvar_manifesto(diretorio, manifesto)

        if i < len(itens):
            time.sleep(0.4)

    return contadores

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Baixa documentos NF-e do portal da Fazenda com prefixos de status e data."
    )
    parser.add_argument(
        "--secao",
        nargs="+",
        choices=list(SECOES.keys()),
        default=list(SECOES.keys()),
        metavar="SECAO",
        help=f"Seções a processar. Opções: {', '.join(SECOES.keys())}",
    )
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Rebaixa arquivos já existentes.",
    )
    args = parser.parse_args()

    session = requests.Session()
    session.headers.update(HEADERS)

    total: dict[str, int] = {"baixado": 0, "renomeado": 0, "pulado": 0, "erro": 0}

    for nome in args.secao:
        cfg = SECOES[nome]
        c = processar_secao(session, nome, cfg, args.forcar)
        for k in total:
            total[k] += c[k]

    print(f"\n{'='*60}")
    print("RESUMO TOTAL")
    print(f"{'='*60}")
    print(f"  ✅ Baixados:   {total['baixado']}")
    print(f"  🔄 Renomeados: {total['renomeado']}")
    print(f"  ⏭️  Pulados:    {total['pulado']}")
    print(f"  ❌ Erros:      {total['erro']}")
    print(f"  📂 Base:       {RAIZ}")


if __name__ == "__main__":
    main()
