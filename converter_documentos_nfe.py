#!/usr/bin/env python3
"""
Converte PDFs e extrai ZIPs de sefaz-documentos/downloads/ para
sefaz-documentos/convertidos/ em formato Markdown.

Regras de status (detectadas pelo prefixo do nome do arquivo):
  Ativos   → vigente-, em-uso-, homologacao-, ou sem prefixo (manuais)
  Inativos → nao-vigente-, deuso-, expirado-

Comportamento:
  - PDF ativo    → converte para .md (incremental: só se mudou)
  - ZIP ativo    → extrai bruto para pasta com mesmo nome (incremental)
  - Inativo      → deleta arquivo/pasta convertido correspondente, se existir
  - Nova versão  → deleta conversão da versão anterior, converte a nova

Uso:
  python converter_documentos_nfe.py                      # todas as seções
  python converter_documentos_nfe.py --secao manuais
  python converter_documentos_nfe.py --secao notas-tecnicas esquemas-xml
  python converter_documentos_nfe.py --forcar             # reconverte tudo
"""

import argparse
import json
import logging
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
import pymupdf4llm

# Força modo sem layout/OCR (PDFs são nativos — não precisam de OCR)
pymupdf4llm._use_layout = False

# ---------------------------------------------------------------------------
# Caminhos
# ---------------------------------------------------------------------------

RAIZ_DOWNLOADS  = Path(__file__).parent / "sefaz-documentos" / "downloads"
RAIZ_CONVERTIDOS = Path(__file__).parent / "sefaz-documentos" / "convertidos"
MANIFESTO_PATH  = RAIZ_CONVERTIDOS / ".manifesto.json"
LOG_PATH        = RAIZ_CONVERTIDOS / "conversao.log"

SECOES = ["manuais", "esquemas-xml", "notas-tecnicas", "informes-tecnicos", "diversos"]

# ---------------------------------------------------------------------------
# Prefixos de status
# ---------------------------------------------------------------------------

PREFIXOS_INATIVOS = ("nao-vigente-", "deuso-", "expirado-")
PREFIXOS_ATIVOS   = ("vigente-", "em-uso-", "homologacao-")


def status_do_arquivo(nome: str) -> str:
    """Retorna 'ativo' ou 'inativo' com base no prefixo do nome."""
    for p in PREFIXOS_INATIVOS:
        if nome.startswith(p):
            return "inativo"
    return "ativo"  # ativos explícitos ou sem prefixo (manuais)


# ---------------------------------------------------------------------------
# Manifesto
# ---------------------------------------------------------------------------

def carregar_manifesto() -> dict:
    if MANIFESTO_PATH.exists():
        try:
            return json.loads(MANIFESTO_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def salvar_manifesto(manifesto: dict) -> None:
    MANIFESTO_PATH.write_text(
        json.dumps(manifesto, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def configurar_log() -> logging.Logger:
    logger = logging.getLogger("converter_nfe")
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")

    # Arquivo
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    # Console (só INFO+)
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)

    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def mtime(path: Path) -> float:
    return path.stat().st_mtime


def agora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def nome_destino_pdf(nome_fonte: str) -> str:
    """Ex.: vigente-2025-12-04-NT_2025.002.pdf → vigente-2025-12-04-NT_2025.002.md"""
    stem = Path(nome_fonte).stem
    return stem + ".md"


def nome_destino_zip(nome_fonte: str) -> str:
    """Ex.: em-uso-2026-01-26-PL_NFGas.zip → em-uso-2026-01-26-PL_NFGas"""
    return Path(nome_fonte).stem  # remove .zip → nome da pasta


# ---------------------------------------------------------------------------
# Leitura do manifesto de downloads (para obter doc_id estável)
# ---------------------------------------------------------------------------

def carregar_manifesto_downloads(secao: str) -> dict:
    """
    Retorna dict: doc_id → {arquivo, status, nome}
    Permite detectar quando um doc_id mudou de nome de arquivo (nova versão).
    """
    m_path = RAIZ_DOWNLOADS / secao / ".manifesto.json"
    if m_path.exists():
        try:
            return json.loads(m_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


# ---------------------------------------------------------------------------
# Conversão PDF → Markdown
# ---------------------------------------------------------------------------

def _converter_pagina(doc: pymupdf.Document, idx: int) -> str:
    """
    Converte uma única página para Markdown.
    Tenta lines_strict → lines → sem tabelas (texto puro) como fallbacks.
    Isso contorna o bug do PyMuPDF com tabelas detectadas sem células.
    """
    path = doc.name
    for strategy in ("lines_strict", "lines", None):
        try:
            kw = {"table_strategy": strategy} if strategy else {}
            return pymupdf4llm.to_markdown(path, pages=[idx], **kw)
        except (ValueError, Exception):
            continue

    # Fallback final: texto puro via pymupdf direto
    page = doc[idx]
    blocos = page.get_text("blocks")
    linhas = []
    for b in sorted(blocos, key=lambda b: (b[1], b[0])):
        txt = b[4].strip()
        if txt:
            linhas.append(txt)
    return "\n\n".join(linhas)


def converter_pdf(fonte: Path, destino: Path, logger: logging.Logger) -> bool:
    """
    Converte PDF para Markdown página a página.
    Páginas que falham nas estratégias de tabela recebem fallback para texto puro.
    Retorna True se ao menos algum conteúdo foi extraído.
    """
    try:
        # Tenta conversão completa primeiro (mais rápida)
        md = pymupdf4llm.to_markdown(
            str(fonte),
            table_strategy="lines_strict",
            show_progress=False,
        )
    except Exception:
        # Fallback: página a página com estratégias alternativas
        logger.debug(f"  ↩️  Fallback página-a-página: {fonte.name}")
        doc = pymupdf.open(str(fonte))
        partes = []
        fallbacks = 0
        for i in range(len(doc)):
            conteudo = _converter_pagina(doc, i)
            if conteudo:
                partes.append(conteudo)
            # Detecta se usou fallback (texto sem pipes = sem tabelas MD)
            if partes and "|" not in partes[-1] and len(doc[i].find_tables().tables) > 0:
                fallbacks += 1
        doc.close()
        if fallbacks:
            logger.debug(f"    {fallbacks} página(s) convertida(s) sem tabelas (bug PyMuPDF)")
        md = "\n\n---\n\n".join(partes)

    if not md.strip():
        logger.error(f"  ❌ Conteúdo vazio após conversão: {fonte.name}")
        return False

    destino.write_text(md, encoding="utf-8")
    kb = len(md.encode()) / 1024
    logger.info(f"  ✅ Convertido ({kb:.0f} KB md): {destino.name}")
    return True


# ---------------------------------------------------------------------------
# Extração ZIP → pasta
# ---------------------------------------------------------------------------

def extrair_zip(fonte: Path, destino_dir: Path, logger: logging.Logger) -> bool:
    """Extrai ZIP para pasta. Retorna True se ok."""
    try:
        if destino_dir.exists():
            shutil.rmtree(destino_dir)
        destino_dir.mkdir(parents=True)
        with zipfile.ZipFile(fonte, "r") as zf:
            zf.extractall(destino_dir)
        n = sum(1 for _ in destino_dir.rglob("*") if _.is_file())
        logger.info(f"  📦 Extraído ({n} arquivo(s)): {destino_dir.name}/")
        return True
    except Exception as e:
        logger.error(f"  ❌ Erro ao extrair {fonte.name}: {e}")
        return False


# ---------------------------------------------------------------------------
# Limpeza de arquivo/pasta convertida
# ---------------------------------------------------------------------------

def deletar_convertido(destino: Path, logger: logging.Logger, motivo: str) -> None:
    if destino.exists():
        if destino.is_dir():
            shutil.rmtree(destino)
            logger.info(f"  🗑️  Deletada pasta: {destino.name}/ [{motivo}]")
        else:
            destino.unlink()
            logger.info(f"  🗑️  Deletado: {destino.name} [{motivo}]")


# ---------------------------------------------------------------------------
# Processamento de uma seção
# ---------------------------------------------------------------------------

def processar_secao(
    secao: str,
    manifesto: dict,
    forcar: bool,
    logger: logging.Logger,
) -> dict:
    contadores = {"convertido": 0, "extraido": 0, "pulado": 0, "deletado": 0, "erro": 0}

    dir_downloads  = RAIZ_DOWNLOADS  / secao
    dir_convertidos = RAIZ_CONVERTIDOS / secao

    if not dir_downloads.exists():
        logger.warning(f"Seção '{secao}': pasta de downloads não encontrada.")
        return contadores

    dir_convertidos.mkdir(parents=True, exist_ok=True)

    # Manifesto de downloads: doc_id → {arquivo, status, nome}
    dl_manifesto = carregar_manifesto_downloads(secao)
    # Inverte: nome_arquivo → doc_id (para lookup rápido)
    arquivo_para_docid = {v["arquivo"]: k for k, v in dl_manifesto.items()}

    logger.info(f"\n{'='*60}")
    logger.info(f"Seção: {secao.upper()}")
    logger.info(f"{'='*60}")

    # Arquivos de downloads (só PDFs e ZIPs)
    arquivos = sorted(
        f for f in dir_downloads.iterdir()
        if f.is_file() and f.suffix.lower() in (".pdf", ".zip") and not f.name.startswith(".")
    )
    logger.info(f"{len(arquivos)} arquivo(s) encontrado(s) em downloads/{secao}/")

    # Rastreia doc_ids que existem ativamente nesta seção
    docids_ativos_vistos = set()

    for fonte in arquivos:
        status = status_do_arquivo(fonte.name)
        doc_id = arquivo_para_docid.get(fonte.name)
        chave  = doc_id or f"{secao}::{fonte.name}"  # fallback se sem manifesto

        logger.debug(f"  Arquivo: {fonte.name} | status={status} | doc_id={doc_id}")

        # --- Arquivo INATIVO → garante que não há conversão correspondente ---
        if status == "inativo":
            entrada = manifesto.get(chave)
            if entrada:
                destino = dir_convertidos / entrada["destino"]
                deletar_convertido(destino, logger, "arquivo inativo")
                del manifesto[chave]
                salvar_manifesto(manifesto)
                contadores["deletado"] += 1
            else:
                logger.debug(f"  ⏭️  Inativo sem conversão anterior: {fonte.name}")
            continue

        # --- Arquivo ATIVO ---
        docids_ativos_vistos.add(chave)

        is_zip = fonte.suffix.lower() == ".zip"
        if is_zip:
            nome_dest = nome_destino_zip(fonte.name)
        else:
            nome_dest = nome_destino_pdf(fonte.name)

        entrada_atual = manifesto.get(chave)

        # Detecta mudança de nome (nova versão do mesmo doc_id)
        if entrada_atual and entrada_atual.get("destino") != nome_dest:
            destino_antigo = dir_convertidos / entrada_atual["destino"]
            deletar_convertido(destino_antigo, logger, "substituído por nova versão")
            contadores["deletado"] += 1
            entrada_atual = None  # força reconversão

        destino = dir_convertidos / nome_dest
        mtime_fonte = mtime(fonte)

        # Verifica se precisa processar
        ja_processado = (
            entrada_atual is not None
            and abs(entrada_atual.get("mtime_fonte", 0) - mtime_fonte) < 1
            and destino.exists()
        )

        if ja_processado and not forcar:
            logger.debug(f"  ⏭️  Sem alterações: {fonte.name}")
            contadores["pulado"] += 1
            continue

        logger.info(f"\n  [{fonte.name}]")

        if is_zip:
            ok = extrair_zip(fonte, destino, logger)
            if ok:
                manifesto[chave] = {
                    "secao":         secao,
                    "fonte":         fonte.name,
                    "destino":       nome_dest,
                    "tipo":          "zip",
                    "mtime_fonte":   mtime_fonte,
                    "data_conversao": agora_iso(),
                }
                salvar_manifesto(manifesto)
                contadores["extraido"] += 1
            else:
                contadores["erro"] += 1
        else:
            ok = converter_pdf(fonte, destino, logger)
            if ok:
                manifesto[chave] = {
                    "secao":         secao,
                    "fonte":         fonte.name,
                    "destino":       nome_dest,
                    "tipo":          "pdf",
                    "mtime_fonte":   mtime_fonte,
                    "data_conversao": agora_iso(),
                }
                salvar_manifesto(manifesto)
                contadores["convertido"] += 1
            else:
                contadores["erro"] += 1

    # --- Detecta entradas no manifesto desta seção que não existem mais em downloads ---
    chaves_secao = [k for k, v in manifesto.items() if v.get("secao") == secao]
    for chave in chaves_secao:
        if chave not in docids_ativos_vistos:
            entrada = manifesto[chave]
            destino = dir_convertidos / entrada["destino"]
            deletar_convertido(destino, logger, "arquivo removido dos downloads")
            del manifesto[chave]
            salvar_manifesto(manifesto)
            contadores["deletado"] += 1

    return contadores


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Converte PDFs NF-e para Markdown e extrai ZIPs."
    )
    parser.add_argument(
        "--secao",
        nargs="+",
        choices=SECOES,
        default=SECOES,
        metavar="SECAO",
        help=f"Seções a processar. Opções: {', '.join(SECOES)}",
    )
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Reconverte todos os arquivos, mesmo os já processados.",
    )
    args = parser.parse_args()

    RAIZ_CONVERTIDOS.mkdir(parents=True, exist_ok=True)
    logger = configurar_log()
    logger.info("=" * 60)
    logger.info(f"Início da conversão — {agora_iso()}")
    logger.info(f"Seções: {', '.join(args.secao)}")
    logger.info(f"Forçar reconversão: {args.forcar}")

    manifesto = carregar_manifesto()
    total = {"convertido": 0, "extraido": 0, "pulado": 0, "deletado": 0, "erro": 0}

    for secao in args.secao:
        c = processar_secao(secao, manifesto, args.forcar, logger)
        for k in total:
            total[k] += c[k]

    logger.info(f"\n{'='*60}")
    logger.info("RESUMO TOTAL")
    logger.info(f"{'='*60}")
    logger.info(f"  ✅ Convertidos (PDF→MD): {total['convertido']}")
    logger.info(f"  📦 Extraídos  (ZIP):     {total['extraido']}")
    logger.info(f"  ⏭️  Pulados    (sem alt): {total['pulado']}")
    logger.info(f"  🗑️  Deletados  (inativos):{total['deletado']}")
    logger.info(f"  ❌ Erros:                {total['erro']}")
    logger.info(f"  📂 Destino: {RAIZ_CONVERTIDOS}")
    logger.info(f"  📋 Log: {LOG_PATH}")


if __name__ == "__main__":
    main()
