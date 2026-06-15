# Docs NF-e SEFAZ — Scraper + Conversor

Baixa a documentação oficial da NF-e do [portal da SEFAZ](https://www.nfe.fazenda.gov.br/portal/)
(manuais, esquemas XML, notas técnicas, informes técnicos, diversos) e converte os PDFs
para Markdown — ideal para base de conhecimento, RAG ou consulta offline.

Dois scripts independentes:

| Script | Função |
|---|---|
| `baixar_documentos_nfe.py` | Faz scraping do portal e baixa PDFs/ZIPs, prefixando cada arquivo com status (`vigente-`, `em-uso-`, `nao-vigente-`...) e data (`YYYY-MM-DD`). |
| `converter_documentos_nfe.py` | Converte os PDFs ativos para Markdown e extrai os ZIPs. Incremental e idempotente: só reprocessa o que mudou e deleta conversões de docs inativos. |

## Por que prefixos de status?

O portal separa os documentos por seção (vigentes / não vigentes / em uso / em desuso).
O scraper rastreia isso e renomeia automaticamente quando um documento muda de status,
mantendo um `.manifesto.json` por seção com o ID estável de cada documento.

## Instalação

```bash
pip install -r requirements.txt
```

## Uso

```bash
# 1) Baixar tudo
python baixar_documentos_nfe.py

# Só uma/algumas seções
python baixar_documentos_nfe.py --secao manuais
python baixar_documentos_nfe.py --secao esquemas-xml notas-tecnicas

# Rebaixar arquivos existentes
python baixar_documentos_nfe.py --forcar

# 2) Converter PDFs → Markdown e extrair ZIPs
python converter_documentos_nfe.py

# Reconverter tudo
python converter_documentos_nfe.py --forcar
```

Seções: `manuais`, `esquemas-xml`, `notas-tecnicas`, `informes-tecnicos`, `diversos`.

## Estrutura gerada

```
sefaz-documentos/
├── downloads/<secao>/      # PDFs e ZIPs originais (+ .manifesto.json)
└── convertidos/<secao>/    # .md convertidos e ZIPs extraídos
```

## Notas

- Idempotente: rodar de novo só pega novidades/mudanças (usa mtime + manifesto).
- Documentos marcados como inativos no portal têm a conversão deletada automaticamente.
- O conteúdo é documentação pública da SEFAZ — este repo contém **apenas os scripts**,
  não os documentos baixados (ver `.gitignore`).

## Licença

MIT
